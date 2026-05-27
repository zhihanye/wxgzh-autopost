"""
微信公众号自动发帖脚本
用法：
  首次登录：python3 wxgzh_auto_post.py --login
  发布文章：python3 wxgzh_auto_post.py --topic "你的主题"
  弹窗选题：python3 wxgzh_auto_post.py
"""

import argparse
import asyncio
import json
import re
import textwrap
import threading
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
from pathlib import Path

import requests
from playwright.async_api import async_playwright

try:
    from bs4 import BeautifulSoup
    _HAS_BS4 = True
except ImportError:
    _HAS_BS4 = False

# ── 配置 ──────────────────────────────────────────────
API_KEY      = "sk-DqjsTxnaPfs8gxyXVnNQ8p22chPPJv7yoibUWXM7fl4rsYQI"
API_ENDPOINT = "https://api.tokenrouter.com/v1/chat/completions"
MODEL        = "anthropic/claude-sonnet-4.5"
COOKIE_FILE  = Path.home() / ".wxgzh_cookie.json"
MP_URL       = "https://mp.weixin.qq.com"
# ──────────────────────────────────────────────────────


def _make_cover(title: str) -> Path:
    """生成公众号封面图（900x383 推荐尺寸）"""
    from PIL import Image, ImageDraw, ImageFont
    W, H = 900, 383
    img = Image.new("RGB", (W, H), color=(34, 34, 34))
    draw = ImageDraw.Draw(img)
    # 简单渐变效果：左侧加一条彩色竖条
    for y in range(H):
        r = int(64 + (y / H) * 80)
        draw.line([(0, y), (8, y)], fill=(r, 180, 120))

    font_candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
    ]
    font = None
    for f in font_candidates:
        if Path(f).exists():
            try:
                font = ImageFont.truetype(f, size=48)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()

    # 自动换行
    max_w = W - 80
    words = list(title)
    lines, line = [], ""
    for ch in words:
        test = line + ch
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] > max_w and line:
            lines.append(line)
            line = ch
        else:
            line = test
    if line:
        lines.append(line)

    total_h = len(lines) * 60
    y = (H - total_h) // 2
    for l in lines:
        bbox = draw.textbbox((0, 0), l, font=font)
        x = (W - (bbox[2] - bbox[0])) // 2
        draw.text((x, y), l, fill=(255, 255, 255), font=font)
        y += 60

    out = Path("/tmp/wxgzh_cover.jpg")
    img.save(out, quality=95)
    return out


def generate_cover_ai(title: str) -> Path:
    """调用 Pollinations AI 生成封面图（900×383）"""
    import urllib.parse
    prompt = (
        f"wide cinematic cover image, dark minimal background, "
        f"no text, professional magazine style, topic about: {title}"
    )
    url = (
        "https://image.pollinations.ai/prompt/"
        + urllib.parse.quote(prompt)
        + f"?width=900&height=383&nologo=true&seed={abs(hash(title)) % 9999}"
    )
    print("  正在 AI 生成封面图（约 15-30 秒）…")
    resp = requests.get(url, timeout=90)
    resp.raise_for_status()
    out = Path("/tmp/wxgzh_ai_cover.jpg")
    out.write_bytes(resp.content)
    return out


def _prepare_uploaded_cover(img_path: str | Path) -> Path:
    """将用户上传的图片裁剪并缩放为 900×383"""
    from PIL import Image
    img = Image.open(img_path).convert("RGB")
    target_ratio = 900 / 383
    w, h = img.size
    if w / h > target_ratio:          # 太宽 → 左右裁
        new_w = int(h * target_ratio)
        img = img.crop(((w - new_w) // 2, 0, (w + new_w) // 2, h))
    else:                              # 太高 → 上下裁
        new_h = int(w / target_ratio)
        img = img.crop((0, (h - new_h) // 2, w, (h + new_h) // 2))
    img = img.resize((900, 383), Image.LANCZOS)
    out = Path("/tmp/wxgzh_cover.jpg")
    img.save(out, quality=95)
    return out


# ── 热榜抓取 ─────────────────────────────────────────
_HOT_APIS = {
    "微博热搜": "https://api.vvhan.com/api/wbhot",
    "知乎热榜": "https://api.vvhan.com/api/zhihuHot",
    "百度热搜": "https://api.vvhan.com/api/baidu/hot",
}

def fetch_hot_topics(source: str = "微博热搜") -> list[str]:
    """从公开 API 拉取热榜话题列表"""
    url = _HOT_APIS.get(source, _HOT_APIS["微博热搜"])
    data = requests.get(url, timeout=10).json()
    if not data.get("success"):
        return []
    items = data.get("data") or data.get("info") or []
    return [item.get("title") or item.get("word") or "" for item in items[:20] if item]


def scrape_article(url: str) -> tuple[str, str]:
    """抓取网页文章的标题和正文"""
    if not _HAS_BS4:
        raise RuntimeError("请先安装依赖：pip3 install beautifulsoup4")
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    resp = requests.get(url, headers=headers, timeout=15)
    resp.encoding = resp.apparent_encoding
    soup = BeautifulSoup(resp.text, "html.parser")

    # 提取标题
    title = ""
    for tag in soup.find_all(["h1", "h2"]):
        t = tag.get_text(strip=True)
        if t:
            title = t
            break
    if not title and soup.title:
        title = (soup.title.string or "").strip()

    # 提取正文（按优先级尝试常见选择器）
    content = ""
    for sel in ["article", "main", ".article-content", ".post-content",
                ".entry-content", ".content", "#content", "#article"]:
        el = soup.select_one(sel)
        if el:
            content = el.get_text(separator="\n", strip=True)
            break
    if not content:
        paras = [p.get_text(strip=True) for p in soup.find_all("p") if len(p.get_text(strip=True)) > 30]
        content = "\n".join(paras[:60])

    return title, content


# ── GUI 选题弹窗 ──────────────────────────────────────
def show_topic_dialog() -> tuple[str, str | None, str, str | None]:
    """
    弹出选题对话框。
    返回 (topic, reference_content, img_mode, img_path)
      img_mode : "ai" | "upload"
      img_path : 用户选择的本地图片路径（img_mode=="upload" 时有效）
    """
    result = {"topic": None, "ref": None, "img_mode": "ai", "img_path": None}

    root = tk.Tk()
    root.title("微信公众号 · 自动发帖")
    root.resizable(False, False)

    # 居中
    W, H = 540, 620
    root.update_idletasks()
    sx, sy = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{W}x{H}+{(sx-W)//2}+{(sy-H)//2}")

    # ── 顶部标题栏
    hdr = tk.Frame(root, bg="#07C160", height=52)
    hdr.pack(fill="x")
    hdr.pack_propagate(False)
    tk.Label(hdr, text="微信公众号自动发帖", font=("PingFang SC", 15, "bold"),
             bg="#07C160", fg="white").pack(expand=True)

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=12, pady=8)

    topic_var = tk.StringVar()

    # ── Tab 1：自定义主题
    t1 = tk.Frame(nb, padx=16, pady=16)
    nb.add(t1, text="  ✏️ 自定义主题  ")
    tk.Label(t1, text="请输入文章主题：", font=("PingFang SC", 12)).pack(anchor="w", pady=(4, 2))
    topic_entry = tk.Entry(t1, textvariable=topic_var, font=("PingFang SC", 13), width=42)
    topic_entry.pack(fill="x", ipady=7)
    topic_entry.focus()
    tk.Label(t1, text="Claude 会根据主题生成 800-1500 字原创文章",
             font=("PingFang SC", 10), fg="#888").pack(anchor="w", pady=(5, 0))

    # ── Tab 2：热榜选题
    t2 = tk.Frame(nb, padx=12, pady=12)
    nb.add(t2, text="  🔥 热榜选题  ")

    ctrl = tk.Frame(t2)
    ctrl.pack(fill="x", pady=(0, 6))
    src_var = tk.StringVar(value="微博热搜")
    src_cb = ttk.Combobox(ctrl, textvariable=src_var, values=list(_HOT_APIS.keys()),
                          width=10, state="readonly")
    src_cb.pack(side="left", padx=(0, 6))
    hot_status = tk.Label(ctrl, text="", font=("PingFang SC", 10), fg="#888")
    hot_status.pack(side="left", padx=4)

    lb_frame = tk.Frame(t2)
    lb_frame.pack(fill="both", expand=True)
    lb = tk.Listbox(lb_frame, font=("PingFang SC", 11), selectmode="single",
                    height=13, activestyle="none", cursor="hand2")
    lb_scroll = ttk.Scrollbar(lb_frame, orient="vertical", command=lb.yview)
    lb.configure(yscrollcommand=lb_scroll.set)
    lb_scroll.pack(side="right", fill="y")
    lb.pack(fill="both", expand=True)

    def _do_fetch():
        hot_status.config(text="获取中…", fg="#888")
        lb.delete(0, "end")
        def _work():
            try:
                topics = fetch_hot_topics(src_var.get())
                root.after(0, lambda: [
                    lb.insert("end", f"  {i+1:2d}.  {t}")
                    for i, t in enumerate(topics)
                ])
                root.after(0, lambda: hot_status.config(
                    text=f"✓ {len(topics)} 条", fg="#07C160"))
            except Exception as e:
                root.after(0, lambda: hot_status.config(text=f"失败: {e}", fg="red"))
        threading.Thread(target=_work, daemon=True).start()

    tk.Button(ctrl, text="刷新", command=_do_fetch,
              bg="#07C160", fg="white", font=("PingFang SC", 10),
              padx=10, relief="flat", cursor="hand2").pack(side="left")

    def _on_lb_select(event):
        idx = lb.curselection()
        if idx:
            raw = lb.get(idx[0]).strip()
            topic_var.set(re.sub(r"^\d+\.\s*", "", raw))
            nb.select(0)

    lb.bind("<<ListboxSelect>>", _on_lb_select)
    lb.bind("<Double-Button-1>", _on_lb_select)
    src_cb.bind("<<ComboboxSelected>>", lambda e: _do_fetch())
    _do_fetch()

    # ── Tab 3：抓取文章改写
    t3 = tk.Frame(nb, padx=12, pady=12)
    nb.add(t3, text="  🌐 抓取文章  ")
    tk.Label(t3, text="粘贴文章 URL，Claude 改写成公众号风格：",
             font=("PingFang SC", 11)).pack(anchor="w", pady=(2, 4))
    url_var = tk.StringVar()
    url_entry = tk.Entry(t3, textvariable=url_var, font=("PingFang SC", 11), width=50)
    url_entry.pack(fill="x", ipady=5)

    scrape_status = tk.Label(t3, text="", font=("PingFang SC", 10), fg="#888")
    scrape_status.pack(anchor="w", pady=(3, 4))

    preview = scrolledtext.ScrolledText(t3, height=9, font=("PingFang SC", 10),
                                        state="disabled", wrap="word", bg="#f7f7f7")
    preview.pack(fill="both", expand=True)

    def _do_scrape():
        url = url_var.get().strip()
        if not url:
            messagebox.showwarning("提示", "请输入 URL", parent=root)
            return
        if not _HAS_BS4:
            messagebox.showerror("缺少依赖",
                "请先安装：pip3 install beautifulsoup4", parent=root)
            return
        scrape_status.config(text="正在抓取…", fg="#888")
        def _work():
            try:
                title, content = scrape_article(url)
                def _update():
                    preview.config(state="normal")
                    preview.delete("1.0", "end")
                    preview.insert("end", f"【标题】{title}\n\n{content[:600]}…")
                    preview.config(state="disabled")
                    result["ref"] = content
                    topic_var.set(f"（改写自：{title[:25]}）" if title else "（网页改写）")
                    scrape_status.config(text=f"✓ 抓取成功，共 {len(content)} 字", fg="#07C160")
                    nb.select(0)
                root.after(0, _update)
            except Exception as e:
                root.after(0, lambda: scrape_status.config(text=f"失败: {e}", fg="red"))
        threading.Thread(target=_work, daemon=True).start()

    tk.Button(t3, text="抓取内容", command=_do_scrape,
              bg="#1677ff", fg="white", font=("PingFang SC", 11),
              padx=14, relief="flat", cursor="hand2").pack(pady=(6, 0))

    # ── 封面图片选区
    img_frame = tk.LabelFrame(root, text="  封面图片  ", font=("PingFang SC", 11),
                              padx=12, pady=10)
    img_frame.pack(fill="x", padx=12, pady=(4, 6))

    img_mode_var = tk.StringVar(value="ai")

    # 行 1：AI 生成
    ai_row = tk.Frame(img_frame)
    ai_row.pack(fill="x", pady=(0, 4))
    tk.Radiobutton(ai_row, text="✨ AI 生成配图（基于文章标题自动生成）",
                   variable=img_mode_var, value="ai",
                   font=("PingFang SC", 11), cursor="hand2").pack(side="left")

    # 行 2：上传图片
    upload_row = tk.Frame(img_frame)
    upload_row.pack(fill="x")
    tk.Radiobutton(upload_row, text="🖼  自己上传图片",
                   variable=img_mode_var, value="upload",
                   font=("PingFang SC", 11), cursor="hand2").pack(side="left")

    upload_name_var = tk.StringVar(value="未选择")
    upload_lbl = tk.Label(upload_row, textvariable=upload_name_var,
                          font=("PingFang SC", 10), fg="#666", width=20, anchor="w")
    upload_lbl.pack(side="left", padx=(6, 4))

    def _pick_image():
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择封面图片",
            filetypes=[("图片文件", "*.jpg *.jpeg *.png *.webp *.gif"), ("所有文件", "*.*")],
            parent=root,
        )
        if path:
            result["img_path"] = path
            upload_name_var.set(Path(path).name)
            img_mode_var.set("upload")

    tk.Button(upload_row, text="选择图片…", command=_pick_image,
              font=("PingFang SC", 10), padx=8, cursor="hand2").pack(side="left")

    # ── 底部发表按钮
    def _on_submit():
        t = topic_var.get().strip()
        if not t:
            messagebox.showwarning("提示", "请输入主题或从热榜点击选择", parent=root)
            return
        if img_mode_var.get() == "upload" and not result["img_path"]:
            messagebox.showwarning("提示", "请先选择封面图片，或改用 AI 生成", parent=root)
            return
        result["topic"] = t
        result["img_mode"] = img_mode_var.get()
        root.destroy()

    btn_frame = tk.Frame(root)
    btn_frame.pack(fill="x", padx=12, pady=(0, 12))
    submit_btn = tk.Button(btn_frame, text="✦  生成文章并发表到公众号",
                           command=_on_submit, bg="#07C160", fg="white",
                           font=("PingFang SC", 13, "bold"), height=2,
                           relief="flat", cursor="hand2", activebackground="#06ad56",
                           activeforeground="white")
    submit_btn.pack(fill="x")

    root.bind("<Return>", lambda e: _on_submit())
    root.mainloop()
    return result["topic"], result["ref"], result["img_mode"], result["img_path"]


# ── 文章生成 ──────────────────────────────────────────
def generate_article(topic: str, reference_content: str | None = None) -> dict:
    """调用 Claude 生成公众号文章，返回 {title, content}"""
    system = "你是一个有温度的公众号作者，文章有观点、有细节、有共鸣。不写干货列表，不写套话，像在跟读者真诚对话。"
    if reference_content:
        user = textwrap.dedent(f"""
            参考以下文章内容，改写成一篇微信公众号文章，用中国读者熟悉的语言和例子，加入你自己的观点和情感，不要直接翻译或照搬。

            参考内容（节选）：
            {reference_content[:3000]}

            要求：
            - 标题：吸引人，20字以内，不用书名号
            - 正文：800-1500字，分段自然，有故事有观点
            - 不要用"首先其次最后"，不要编号列表
            - 结尾要有一句能引发评论的话

            只输出 JSON，不要其他内容：
            {{
              "title": "标题",
              "content": "正文（段落之间用两个换行分隔）"
            }}
        """).strip()
    else:
        user = textwrap.dedent(f"""
            写一篇关于「{topic}」的微信公众号文章。

            要求：
            - 标题：吸引人，20字以内，不用书名号
            - 正文：800-1500字，分段自然，有故事有观点
            - 不要用"首先其次最后"，不要编号列表
            - 结尾要有一句能引发评论的话

            只输出 JSON，不要其他内容：
            {{
              "title": "标题",
              "content": "正文（段落之间用两个换行分隔）"
            }}
        """).strip()

    resp = requests.post(
        API_ENDPOINT,
        headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        json={"model": MODEL, "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ], "temperature": 0.9, "max_tokens": 3000},
        timeout=90,
    )
    resp.raise_for_status()
    raw = resp.json()["choices"][0]["message"]["content"]
    # 提取 JSON 块
    start, end = raw.find("{"), raw.rfind("}")
    json_str = raw[start:end+1]
    try:
        return json.loads(json_str)
    except json.JSONDecodeError:
        # 用正则单独提取 title 和 content
        import re
        title_m = re.search(r'"title"\s*:\s*"([^"]+)"', json_str)
        content_m = re.search(r'"content"\s*:\s*"([\s\S]+?)"\s*}', json_str)
        if title_m and content_m:
            return {
                "title": title_m.group(1),
                "content": content_m.group(1).replace("\\n", "\n"),
            }
        raise


async def login():
    """扫码登录公众号，保存 cookie"""
    print("正在打开浏览器，请扫码登录公众号...")
    print("登录成功后程序会自动保存 Cookie，无需手动操作。")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(MP_URL)

        # 等待登录完成（等待页面出现后台特征元素）
        print("等待登录中，请在浏览器扫码或输入账号密码...")
        await page.wait_for_function(
            "() => window.location.href.includes('cgi-bin') || document.querySelector('.mp-nav') !== null",
            timeout=300000
        )
        await asyncio.sleep(2)

        # 保存登录状态
        await context.storage_state(path=str(COOKIE_FILE))
        await browser.close()
        print(f"登录成功！Cookie 已保存到 {COOKIE_FILE}")


async def publish(title: str, content: str, cover_path: Path | None = None):
    """用保存的 cookie 自动发布文章"""
    if not COOKIE_FILE.exists():
        print("未找到登录状态，请先运行 --login")
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, slow_mo=500)
        context = await browser.new_context(
            storage_state=str(COOKIE_FILE),
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()

        # 进入公众号后台
        print("正在打开公众号后台...")
        await page.goto(MP_URL)
        await page.wait_for_load_state("networkidle")
        await asyncio.sleep(3)

        # 点击「新的创作 → 文章」
        print("正在进入写文章页面...")
        new_btn = page.locator(".new-creation__menu-content").filter(has_text="文章").first
        await new_btn.click()
        await page.wait_for_load_state("networkidle")
        await asyncio.sleep(3)

        # 等待新标签页打开并切换
        await asyncio.sleep(2)
        if len(context.pages) > 1:
            page = context.pages[-1]
        await page.wait_for_load_state("networkidle")
        await asyncio.sleep(3)

        # 切换到编辑器 frame
        editor_frame = next((f for f in page.frames if "appmsg_edit" in f.url), page.frames[0])

        # 填写标题
        print("正在填写标题...")
        title_el = editor_frame.locator("[data-placeholder='请在这里输入标题']").first
        await title_el.wait_for(state="visible", timeout=15000)
        await title_el.click()
        await page.keyboard.type(title)
        await asyncio.sleep(1)

        # 填写正文
        print("正在填写正文...")
        content_el = editor_frame.locator("div.ProseMirror").last
        await content_el.wait_for(state="visible", timeout=15000)
        await content_el.click()
        await asyncio.sleep(0.5)

        paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
        for i, para in enumerate(paragraphs):
            await page.keyboard.type(para)
            if i < len(paragraphs) - 1:
                await page.keyboard.press("Enter")
                await page.keyboard.press("Enter")
            await asyncio.sleep(0.2)

        await asyncio.sleep(2)

        # 准备封面图（外部传入 > PIL 文字兜底）
        if cover_path is None:
            cover_path = _make_cover(title)
        print("正在插入封面图到正文...")
        file_inputs = page.locator("input[type='file']")
        if await file_inputs.count() > 0:
            await file_inputs.first.set_input_files(str(cover_path))
            await asyncio.sleep(5)
            print("  封面图已插入正文")

        # 点击发表，弹出设置面板
        print("正在点击发表...")
        await page.locator("button:has-text('发表')").first.click()
        await asyncio.sleep(3)

        # 打开封面下拉菜单
        print("正在设置封面...")
        cover_area = page.locator(".select-cover_outer_drop").first
        await cover_area.click(force=True)
        await asyncio.sleep(0.8)

        visible_items = await page.evaluate("""
            () => {
                const targets = ['从正文选择', '从图片库选择', '微信扫码上传'];
                const result = [];
                for (const el of document.querySelectorAll('li, a, span, div, button')) {
                    const text = el.textContent.trim();
                    if (!targets.includes(text)) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0) {
                        result.push({text, x: rect.x + rect.width/2, y: rect.y + rect.height/2,
                                     cls: el.className.toString().substring(0, 60)});
                    }
                }
                return result;
            }
        """)
        print(f"  可见菜单项: {visible_items}")

        from_content = next((i for i in visible_items if i['text'] == '从正文选择'), None)
        from_lib = next((i for i in visible_items if i['text'] == '从图片库选择'), None)

        async def click_dialog_thumbnail():
            """在 dialog 中点击第一个可见的图片缩略图（跨 frame 搜索）"""
            # 用所有 frame 的 evaluate 来找缩略图坐标
            for frame in page.frames:
                coords = await frame.evaluate("""() => {
                    const dialog = document.querySelector('.weui-desktop-dialog__wrp');
                    if (!dialog) return null;
                    for (const li of dialog.querySelectorAll('ul li')) {
                        const rect = li.getBoundingClientRect();
                        if (rect.width > 40 && rect.height > 40 && rect.y > 0 && rect.y < window.innerHeight)
                            return {x: rect.x + rect.width/2, y: rect.y + rect.height/2};
                    }
                    for (const el of dialog.querySelectorAll('canvas')) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 40 && rect.height > 40 && rect.y > 0 && rect.y < window.innerHeight)
                            return {x: rect.x + rect.width/2, y: rect.y + rect.height/2};
                    }
                    for (const el of dialog.querySelectorAll('*')) {
                        const rect = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        if (rect.width > 60 && rect.height > 60 && rect.y > 80 && rect.y < window.innerHeight - 80
                            && style.backgroundImage && style.backgroundImage !== 'none')
                            return {x: rect.x + rect.width/2, y: rect.y + rect.height/2};
                    }
                    return null;
                }""")
                if coords:
                    # frame 内的坐标需要加上 frame 在页面中的偏移
                    iframe_box = await frame.frame_element().bounding_box() if frame != page.main_frame else None
                    ox = iframe_box['x'] if iframe_box else 0
                    oy = iframe_box['y'] if iframe_box else 0
                    cx, cy = coords['x'] + ox, coords['y'] + oy
                    await page.mouse.click(cx, cy)
                    print(f"    点击缩略图 @ ({cx:.0f}, {cy:.0f})")
                    return True
            return False

        async def click_dialog_next():
            """点击 dialog 中的下一步/确定/完成按钮（跨 frame 搜索）"""
            for text in ['下一步', '确定', '完成', '确认', '选好了']:
                btn = page.get_by_role('button', name=text)
                cnt = await btn.count()
                if cnt > 0:
                    box = await btn.first.bounding_box()
                    if box:
                        cx = box['x'] + box['width'] / 2
                        cy = box['y'] + box['height'] / 2
                        await page.mouse.click(cx, cy)
                        print(f"    点击确认按钮「{text}」@ ({cx:.0f}, {cy:.0f})")
                        return True
            return False

        async def click_crop_confirm():
            """在编辑封面（裁剪）对话框中点击完成/确认（非取消）"""
            # 取所有可见的按钮，打印它们，然后点第一个非取消按钮
            btns = await page.evaluate("""() => {
                const result = [];
                for (const btn of document.querySelectorAll('button')) {
                    const t = btn.textContent.trim();
                    const rect = btn.getBoundingClientRect();
                    if (rect.width > 0 && rect.y > 0 && rect.y < window.innerHeight)
                        result.push({text: t, x: Math.round(rect.x + rect.width/2), y: Math.round(rect.y + rect.height/2)});
                }
                return result;
            }""")
            print(f"    当前可见按钮: {btns}")
            # 点第一个像"完成"/"确认"/"下一步"的按钮
            for btn in btns:
                if btn['text'] in ('完成', '确认', '保存', '确定'):
                    await page.mouse.click(btn['x'], btn['y'])
                    print(f"    点击「{btn['text']}」@ ({btn['x']}, {btn['y']})")
                    return True
            return False

        if from_content:
            await page.mouse.click(from_content['x'], from_content['y'])
            print(f"  点击从正文选择 @ ({from_content['x']:.0f}, {from_content['y']:.0f})")
            await asyncio.sleep(2)
            await click_dialog_thumbnail()
            await asyncio.sleep(1)
            await page.screenshot(path="/tmp/wxgzh_picker.png")
            await click_dialog_next()
            await asyncio.sleep(2)
            await page.screenshot(path="/tmp/wxgzh_crop.png")
            print("  裁剪截图: /tmp/wxgzh_crop.png")
            await click_crop_confirm()

        elif from_lib:
            await page.mouse.click(from_lib['x'], from_lib['y'])
            print(f"  点击从图片库选择 @ ({from_lib['x']:.0f}, {from_lib['y']:.0f})")
            await asyncio.sleep(3)
            # 上传封面图 → 上传后自动选中
            lib_input = page.locator('.weui-desktop-dialog input[type="file"]')
            if await lib_input.count() > 0:
                await lib_input.first.set_input_files(str(cover_path))
                await asyncio.sleep(6)
                print("  已上传封面图（自动选中）")
            # 点下一步（上传后已自动选中）
            await click_dialog_next()
            await asyncio.sleep(2)
            await page.screenshot(path="/tmp/wxgzh_crop.png")
            print("  裁剪截图: /tmp/wxgzh_crop.png")
            await click_crop_confirm()

        else:
            # 兜底：dispatch 从正文选择
            print("  dispatch click 从正文选择")
            await page.evaluate("""
                () => {
                    const el = document.querySelector('.js_selectCoverFromContent');
                    if (el) el.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
                }
            """)
            await asyncio.sleep(2)
            await click_dialog_thumbnail()
            await asyncio.sleep(1)
            await click_dialog_next()
            await asyncio.sleep(2)
            await page.screenshot(path="/tmp/wxgzh_crop.png")
            print("  裁剪截图: /tmp/wxgzh_crop.png")
            await click_crop_confirm()

        await asyncio.sleep(2)
        await page.screenshot(path="/tmp/wxgzh_after_cover.png")
        print("  封面设置后截图: /tmp/wxgzh_after_cover.png")

        # 点设置面板底部的发表按钮
        print("正在确认发表...")
        publish_btn = page.get_by_role('button', name='发表').last
        await publish_btn.click(force=True)
        await asyncio.sleep(3)

        # 处理服务声明同意弹窗（首次发布）
        agree_btn = page.get_by_role('button', name='同意以上声明')
        if await agree_btn.count() > 0:
            await agree_btn.click()
            print("  已同意服务声明")
            await asyncio.sleep(3)

        # 处理最终发表确认弹窗（群发通知/定时发表设置）
        # 此弹窗有独立的「发表」按钮，需再次点击
        final_btns = await page.evaluate("""() => {
            const result = [];
            for (const btn of document.querySelectorAll('button')) {
                const t = btn.textContent.trim();
                if (t !== '发表') continue;
                const rect = btn.getBoundingClientRect();
                if (rect.width > 0 && rect.y > 0 && rect.y < window.innerHeight)
                    result.push({x: Math.round(rect.x + rect.width/2), y: Math.round(rect.y + rect.height/2)});
            }
            return result;
        }""")
        print(f"  当前「发表」按钮坐标: {final_btns}")
        # 选择居中的那个按钮（弹窗内的发表），排除右侧设置面板的发表（x > 1000）
        dialog_btn = next((b for b in final_btns if b['x'] < 1000), None) or (final_btns[0] if final_btns else None)
        if dialog_btn:
            await page.mouse.click(dialog_btn['x'], dialog_btn['y'])
            print(f"  已点击最终发表 @ ({dialog_btn['x']}, {dialog_btn['y']})")
            await asyncio.sleep(3)

        # 处理「已开启群发通知」确认弹窗（继续发表）
        continue_btn = page.get_by_role('button', name='继续发表')
        if await continue_btn.count() > 0:
            await continue_btn.click()
            print("  已点击继续发表")
            await asyncio.sleep(3)

        # 处理微信安全验证（扫码）
        qr_text = page.locator("text=扫码后，请联系管理员进行验证")
        if await qr_text.count() > 0:
            await page.screenshot(path="/tmp/wxgzh_qrcode.png")
            print("\n⚠️  需要微信扫码验证！请用手机扫码（二维码截图: /tmp/wxgzh_qrcode.png）")
            print("   扫码完成后脚本会自动继续...")
            # 等待二维码对话框消失（最多 3 分钟）
            try:
                await page.wait_for_selector(
                    "text=扫码后，请联系管理员进行验证",
                    state="hidden",
                    timeout=180000,
                )
                print("   验证完成！")
                await asyncio.sleep(3)
            except Exception:
                print("   验证等待超时，继续...")

        await page.screenshot(path="/tmp/wxgzh_published.png")
        print("  发表后截图: /tmp/wxgzh_published.png")
        print("发表完成！")

        await asyncio.sleep(3)
        await browser.close()


async def main():
    parser = argparse.ArgumentParser(description="微信公众号自动发帖")
    parser.add_argument("--login",  action="store_true", help="扫码登录")
    parser.add_argument("--topic",  default=None, help="文章主题（省略则弹出 GUI）")
    args = parser.parse_args()

    if args.login:
        await login()
        return

    ref_content = None
    img_mode = "ai"
    img_path = None
    if args.topic:
        topic = args.topic
    else:
        # 弹出 GUI 选题对话框
        topic, ref_content, img_mode, img_path = show_topic_dialog()
        if not topic:
            print("已取消")
            return

    mode = "（基于抓取内容改写）" if ref_content else ""
    print(f"[1/3] 正在生成文章：{topic} {mode}")
    data = generate_article(topic, ref_content)
    print(f"  标题：{data['title']}")
    print(f"  正文预览：{data['content'][:80]}...")

    # 生成/准备封面图
    cover: Path | None = None
    if img_mode == "upload" and img_path:
        print(f"[2/3] 正在处理上传的封面图…")
        cover = _prepare_uploaded_cover(img_path)
    elif img_mode == "ai":
        print(f"[2/3] 正在 AI 生成封面图…")
        try:
            cover = generate_cover_ai(data["title"])
            print(f"  AI 封面图已生成：{cover}")
        except Exception as e:
            print(f"  AI 生图失败（{e}），改用文字封面")
            cover = None  # 降级到 PIL 文字封面

    print("[3/3] 正在发布到公众号")
    await publish(data["title"], data["content"], cover_path=cover)


if __name__ == "__main__":
    asyncio.run(main())
