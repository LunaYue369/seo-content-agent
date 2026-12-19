"""User-facing Slack strings in English and Chinese, plus language detection for a conversation."""

import re

import config as cfg

_STRINGS = {
    "stage_template":       {"en": "Selecting template & layout",       "zh": "选择模板和布局"},
    "stage_web":            {"en": "Researching competitor articles",    "zh": "调研竞品文章"},
    "stage_write":          {"en": "Writing blog content",              "zh": "撰写博客内容"},
    "stage_review":         {"en": "Reviewing content quality",         "zh": "审核内容质量"},
    "stage_rewrite":        {"en": "Revising based on feedback",        "zh": "根据反馈修改中"},
    "stage_image":          {"en": "Processing images",                 "zh": "处理图片"},
    "stage_render":         {"en": "Assembling final preview",          "zh": "组装最终预览"},
    "stage_done":           {"en": "Complete!",                         "zh": "完成！"},

    "stage_scrape":         {"en": "Scraping trending keywords",        "zh": "抓取热门关键词"},
    "stage_research":       {"en": "Analyzing SEO opportunities",       "zh": "分析 SEO 机会"},
    "stage_artist":         {"en": "Enhancing image prompts",           "zh": "优化图片提示词"},
    "stage_image_gen":      {"en": "Generating images (Seedream)",      "zh": "生成图片 (Seedream)"},
    "stage_render_html":    {"en": "Assembling final HTML",             "zh": "组装最终 HTML"},
    "stage_publish":        {"en": "Publishing to WordPress",           "zh": "发布到 WordPress"},

    "generating_for":       {"en": "Generating blog for {name}",        "zh": "正在为 {name} 生成博客"},

    "blog_ready":           {"en": "Blog Ready for Review",             "zh": "博客已生成，请审核"},
    "blog_failed":          {"en": "Blog Generation Failed",            "zh": "博客生成失败"},
    "review_score":         {"en": "Review Score",                      "zh": "审核评分"},
    "seo_checks_ok":         {"en": "SEO checks passed",                  "zh": "SEO 检查通过"},
    "seo_checks_failed":     {"en": "SEO checks blocked publishing",      "zh": "SEO 硬性检查已阻断"},
    "seo_checks_more":       {"en": "and {n} more passed",                "zh": "另有 {n} 项通过"},
    "channel_atoms":         {"en": "Derived for other channels",         "zh": "派生的渠道内容"},
    "tags":                 {"en": "Tags",                              "zh": "标签"},
    "images":               {"en": "image",                             "zh": "张图片"},
    "images_label":         {"en": "Images",                            "zh": "图片"},
    "images_plural":        {"en": "images",                            "zh": "张图片"},
    "template":             {"en": "Template",                          "zh": "模板"},
    "layout":               {"en": "Layout",                            "zh": "布局"},
    "time":                 {"en": "Time",                              "zh": "耗时"},
    "cost":                 {"en": "Cost",                              "zh": "费用"},
    "open_preview":         {"en": "Open Preview in Browser",           "zh": "在浏览器中预览"},
    "reply_hint":           {"en": "Reply in this thread to request changes, or use the buttons below.", "zh": "在此对话中回复修改意见，或使用下方按钮操作。"},
    "publish_wp":           {"en": "Publish to WordPress",              "zh": "发布到 WordPress"},
    "regenerate":           {"en": "Regenerate",                        "zh": "重新生成"},

    "confirm_generate":     {"en": "Confirm & Generate",                "zh": "确认并生成"},
    "confirm_edit":         {"en": "Let me adjust...",                  "zh": "我再调整一下..."},

    "starting_generation":  {"en": "Starting blog generation, please wait...",        "zh": "开始生成博客，请稍候..."},
    "still_generating":     {"en": "Still generating, please wait...",                "zh": "还在生成中，请稍候..."},
    "confirm_or_adjust":    {"en": "Click *Confirm & Generate* to start, or tell me what to adjust.", "zh": "点击 *确认并生成* 开始，或告诉我需要调整的地方。"},
    "click_or_change":      {"en": "Click a button above, or tell me what you'd like to change.",     "zh": "点击上方按钮，或告诉我你想修改什么。"},
    "no_problem_adjust":    {"en": "No problem! Tell me what you'd like to change.",  "zh": "没问题！告诉我你想调整什么。"},
    "regenerating":         {"en": "Regenerating blog from scratch...",               "zh": "正在从头重新生成博客..."},
    "session_expired":      {"en": "Session expired. Please start a new conversation.", "zh": "会话已过期，请开始新的对话。"},
    "working_on_mods":      {"en": "Working on your modifications...",                "zh": "正在处理你的修改..."},
    "no_draft_to_modify":   {"en": "No existing draft to modify — generating a new blog instead.", "zh": "没有可修改的草稿，将生成新博客。"},
    "gen_failed":           {"en": "Blog generation failed: {error}\n\nPlease try again or adjust your request.", "zh": "博客生成失败：{error}\n\n请重试或调整你的要求。"},

    "received_images":      {"en": "Received {count} image(s)",         "zh": "已收到 {count} 张图片"},
    "total_images":         {"en": "total: {total}",                    "zh": "共 {total} 张"},

    "publishing":           {"en": "Publishing *{title}* to WordPress...",  "zh": "正在将 *{title}* 发布到 WordPress..."},
    "publish_failed":       {"en": "Publish failed:",                       "zh": "发布失败："},
    "publish_error":        {"en": "Publish error:",                        "zh": "发布出错："},

    "round":                {"en": "round",                             "zh": "轮"},
    "rounds":               {"en": "rounds",                            "zh": "轮"},
}


def ui_lang(requested: str = "en") -> str:
    """The single place that decides the UI language."""
    return (cfg.SLACK_UI_LANG or "").strip() or requested


def t(key: str, lang: str = "en", **kwargs) -> str:
    """Look up a UI string by key and language, with formatting arguments."""
    lang = ui_lang(lang)
    entry = _STRINGS.get(key, {})
    text = entry.get(lang, entry.get("en", key))
    if kwargs:
        text = text.format(**kwargs)
    return text


_CJK_RE = re.compile(
    r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]'
)


def detect_language(text: str) -> str:
    """Detect the language of one message from its characters."""
    if _CJK_RE.search(text or ""):
        return "zh"
    return "en"


_EN_MIN_LATIN_CHARS = 8

_LATIN_RE = re.compile(r"[A-Za-z]")


def resolve_language(current: str, text: str) -> str:
    """Update a session's language from a new message, with hysteresis so one word does not flip it."""
    current = current or "en"
    if not text:
        return current
    if _CJK_RE.search(text):
        return "zh"
    if len(_LATIN_RE.findall(text)) >= _EN_MIN_LATIN_CHARS:
        return "en"
    return current
