"""把审核卡片数据渲染成飞书 Card 2.0 交互卡片。"""

from __future__ import annotations

from lark_oapi.channel.card import new_card

STATUS_TITLES = {
    "pending": "行业热点待审核",
    "approved": "行业热点已确认",
    "rejected": "行业热点已拒绝",
    "committed": "行业热点已入库",
}
STATUS_TEMPLATES = {
    "pending": "blue",
    "approved": "green",
    "rejected": "grey",
    "committed": "green",
}


def build_review_card(card: dict) -> dict:
    status = str(card.get("status") or "pending")
    builder = new_card().header(
        title=STATUS_TITLES.get(status, "行业热点"),
        template=STATUS_TEMPLATES.get(status, "blue"),
    )

    tags = "、".join(str(tag) for tag in (card.get("tags") or []))
    lines = [
        f"**{card.get('title') or ''}**",
        "",
        str(card.get("summary") or ""),
        "",
        f"维度：{card.get('dimension') or ''}",
        f"标签：{tags}",
        f"来源：{card.get('source') or ''}",
    ]
    if card.get("url"):
        lines.append(f"原文：[打开链接]({card['url']})")
    lines.append(
        f"草稿：<font color='grey'>{(card.get('draft_hash') or '')[:12]}</font>"
    )
    if card.get("commit_sha"):
        lines.append(
            f"已入库：<font color='grey'>{str(card['commit_sha'])[:12]}</font>"
        )
    builder = builder.markdown("\n".join(lines)).divider()

    if status in ("pending", "approved"):
        builder = builder.buttons(
            [
                {
                    "label": "确认入库",
                    "style": "primary",
                    "action": {
                        "action": "approve",
                        "article_id": card.get("article_id"),
                        "draft_hash": card.get("draft_hash"),
                    },
                },
                {
                    "label": "拒绝",
                    "style": "danger",
                    "action": {
                        "action": "reject",
                        "article_id": card.get("article_id"),
                        "draft_hash": card.get("draft_hash"),
                    },
                },
            ]
        )
    elif status == "rejected":
        builder = builder.markdown(
            "<font color='grey'>已拒绝；如需重新入库，请在群里重新发送这个链接并让审核人确认新版草稿。</font>"
        )
    else:
        builder = builder.markdown(
            "<font color='grey'>已入库，无需再确认。</font>"
        )
    return builder.to_dict()
