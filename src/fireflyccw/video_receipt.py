"""Render incomplete browser_video receipts without trusting page text."""


def share_notice(report: object) -> str | None:
    """None for unrelated output, empty for completed shares, text for exceptions."""
    if not isinstance(report, str):
        return None
    head = report.partition("【不可信网页数据】")[0].strip()
    head = head.replace("目标群", "目标会话").replace("群里出现", "会话中出现")
    if head.startswith("分享进度（只读）："):
        state = head.removeprefix("分享进度（只读）：")
        if state.startswith("已确认") and not any(
            word in state for word in ("尚未发送", "回执不明", "未保存")
        ):
            return ""
        if state.startswith(("未确认送达", "会话中出现本账号的新卡片")):
            notice = ("我在会话里看到了自己发的新卡片，但没核对到视频编号。"
                      if state.startswith("会话中出现") else "上次分享的视频还没确认送达，我没有重发。")
            if "理由尚未发送" in state:
                return notice + "点评还没发。"
            if "理由已确认" in state:
                return notice + "点评已确认发出。"
            if "理由回执不明" in state:
                return notice + "点评也还没收到回执。"
            if "旧记录未保存" in state:
                return notice + "旧记录里查不到点评状态。"
            return notice
        return "上次分享" + state.replace("理由", "点评").replace("勿重发", "我没有重发")
    if head.startswith("视频分享结果未确认"):
        if "视频链接" in head:
            subject = "视频链接和点评" if "视频链接和推荐理由" in head else "视频链接"
            return f"{subject}是否送达还没确认，我没有重发。"
        notice = ("我在会话里看到了自己发的新卡片，但没核对到视频编号。"
                  if head.startswith("视频分享结果未确认，目标会话出现了本账号的新视频卡片")
                  else "我还没能确认视频卡片是否送达，没有重发。")
    elif head.startswith("已确认视频分享成功。"):
        if head == "已确认视频分享成功。" or head.startswith("已确认视频分享成功。已在目标会话确认发出分享理由。"):
            return ""
        notice = "视频卡片已确认送达。"
    elif head.startswith("页面提示视频分享失败"):
        return "页面提示分享失败，点评也没发。"
    elif head.startswith("该视频已向同一对象尝试分享"):
        return "这条视频之前尝试分享过，是否送达还没确认，我没有重发。"
    elif head.startswith(("分享理由发送结果未确认", "分享理由已尝试发送")):
        return "之前尝试过发送点评，是否送达还没确认，我没有重发。"
    elif head.startswith("页面提示分享理由发送失败"):
        return "页面提示点评发送失败。"
    elif head.startswith(("此前已确认分享成功", "已在目标会话确认发出视频链接", "已在目标会话确认补发分享理由")):
        return ""
    else:
        return None
    if head.startswith("视频分享结果未确认，未发理由"):
        return notice + "点评还没发。"
    if "。已在目标会话确认发出分享理由。" in head.partition("点评未确认。")[0]:
        return notice + "点评已确认发出。"
    if "。发现相同点评，" in head:
        return notice + "会话里已经有相同的点评，我没再发。"
    if "。点评" in head:
        return notice + "点评还没确认送达。"
    return notice
