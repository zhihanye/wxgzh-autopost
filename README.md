# 微信公众号自动发帖脚本

自动生成并发布微信公众号文章，支持 AI 写作、热榜选题、文章转载。

## 功能

- **自定义选题** — 输入主题，AI 自动生成文章
- **热榜选题** — 从微博/知乎/百度热榜选取话题
- **文章抓取** — 输入 URL，抓取内容后让 AI 改写
- **封面图** — AI 自动生成或自行上传图片

## 依赖安装

```bash
pip install playwright requests pillow beautifulsoup4
playwright install chromium
```

## 配置

```bash
export WXGZH_API_KEY=your_api_key_here
```

API 默认使用 `https://api.tokenrouter.com`，兼容 OpenAI 格式。

## 首次使用（扫码登录）

```bash
python3 wxgzh_auto_post.py --login
```

## 发布文章

```bash
# 弹窗选题（推荐）
python3 wxgzh_auto_post.py

# 直接指定主题
python3 wxgzh_auto_post.py --topic "你的主题"
```
