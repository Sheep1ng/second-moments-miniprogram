from __future__ import annotations

import json
import random
import unittest

from backend.app.ai.planner import (
    MAX_COMMENT_PARTS,
    MAX_MULTIPART_COMMENTS,
    MAX_TOP_LEVEL_COMMENTS,
    MAX_TOP_LEVEL_LIKES,
    PlanParseError,
    evaluate_post_guardrails,
    fallback_engagement_plan,
    parse_engagement_plan,
)
from backend.app.models import Post, PostImage


def _post(content: str, image_count: int = 0) -> Post:
    return Post(
        author_id=1,
        content=content,
        images=[
            PostImage(
                url=f"/uploads/test-{index}.png",
                width=1,
                height=1,
                sort_order=index,
            )
            for index in range(image_count)
        ],
    )


class EngagementPlannerTests(unittest.TestCase):
    def test_simple_post_has_conservative_ceilings(self) -> None:
        simple = _post("下班路上看见了一场很慢的晚霞。")
        rich = _post(
            "今天下班路上看见了一场很慢的晚霞，云是橘粉色的，风也刚好，"
            "站在天桥上看了十分钟，突然觉得这一周也没那么难熬。"
            "拍了几张照片，虽然手机没拍出肉眼的一半好看，还是想记一下这个瞬间。",
            3,
        )
        simple_limits = evaluate_post_guardrails(simple)
        rich_limits = evaluate_post_guardrails(rich)

        self.assertLessEqual(simple_limits.max_comments, 3)
        self.assertLessEqual(simple_limits.max_likes, 10)
        self.assertGreaterEqual(simple_limits.max_comments, 1)
        self.assertGreater(rich_limits.max_comments, simple_limits.max_comments + 3)
        self.assertGreater(rich_limits.max_likes, simple_limits.max_likes + 5)
        self.assertLessEqual(rich_limits.max_comments, MAX_TOP_LEVEL_COMMENTS)
        self.assertLessEqual(rich_limits.max_likes, MAX_TOP_LEVEL_LIKES)

    def test_pure_image_without_vision_has_no_comment_allowance(self) -> None:
        guardrails = evaluate_post_guardrails(
            _post("", 2),
            vision_enabled=False,
        )
        self.assertFalse(guardrails.allow_comments)
        self.assertEqual(guardrails.max_comments, 0)
        self.assertGreaterEqual(guardrails.max_likes, 1)

    def test_plan_parser_clamps_counts_and_removes_repetition(self) -> None:
        guardrails = evaluate_post_guardrails(
            _post("第一次看这部番，画面好漂亮，但番名一直没记住。")
        )
        raw = json.dumps(
            {
                "summary": "二次元日常，轻量互动",
                "topic_tags": ["动漫", "截图"],
                "like_count": 99,
                "comments": [
                    {
                        "audience_role": "insider",
                        "length": "short",
                        "topic": "动漫",
                        "direction": "圈内人只聊能确认的画面风格和氛围，不编造番名。",
                    },
                    {
                        "audience_role": "outsider",
                        "length": "tiny",
                        "topic": "动漫",
                        "direction": "圈外人老实说一句番名认不出，顺手蹲个名字。",
                    },
                    {
                        "audience_role": "圈外人",
                        "length": "tiny",
                        "topic": "动漫",
                        "direction": "另一个圈外人反复说番名认不出来。",
                    },
                    {
                        "audience_role": "passerby",
                        "length": "long",
                        "topic": "日常",
                        "direction": "极简路人只回两个字：好看。",
                    },
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "日常",
                        "direction": "极简路人只回两个字：好看。",
                    },
                ],
            },
            ensure_ascii=False,
        )
        draft = parse_engagement_plan(raw, guardrails)
        directions = [item.direction for item in draft.comments]
        self.assertEqual(draft.like_count, guardrails.max_likes)
        self.assertLessEqual(len(draft.comments), guardrails.max_comments)
        self.assertEqual(len(directions), len(set(directions)))
        self.assertLessEqual(
            sum("番名认不出" in item for item in directions),
            1,
        )
        self.assertFalse(any("番名认不出来" in item for item in directions))
        passerby = [
            item for item in draft.comments if item.audience_role == "passerby"
        ]
        self.assertTrue(passerby)
        self.assertTrue(all(item.length == "tiny" for item in passerby))

    def test_invalid_plan_json_is_rejected(self) -> None:
        guardrails = evaluate_post_guardrails(_post("普通的一条朋友圈"))
        with self.assertRaises(PlanParseError):
            parse_engagement_plan("我觉得这条可以随便评一下", guardrails)

    def test_plan_parser_plans_sparse_multipart_comments_with_hard_caps(self) -> None:
        guardrails = evaluate_post_guardrails(
            _post(
                "今天下班路上看见了一场很慢的晚霞，云是橘粉色的，风也刚好，"
                "站在天桥上看了十分钟，突然觉得这一周也没那么难熬。"
                "拍了几张照片，虽然手机没拍出肉眼的一半好看，还是想记一下这个瞬间。"
                "回家的路上还买了一杯热豆浆，走到楼下时天已经暗了，"
                "路灯亮起来的那一刻，忽然很想把这样普通又安静的一天留久一点。"
            )
        )
        self.assertEqual(guardrails.max_multipart_comments, MAX_MULTIPART_COMMENTS)
        raw = json.dumps(
            {
                "like_count": 8,
                "comments": [
                    {
                        "audience_role": "insider",
                        "length": "medium",
                        "topic": "晚霞",
                        "direction": "先注意晚霞颜色，再补充站在桥上的感受。",
                        "parts": [
                            {"length": "short", "direction": "先说橘粉色晚霞很抓眼。"},
                            {"length": "short", "direction": "补充站了十分钟仍舍不得走。"},
                            {"length": "medium", "direction": "又说手机没拍出现场的层次。"},
                            {"length": "short", "direction": "第四段超过硬上限。"},
                        ],
                    },
                    {
                        "audience_role": "outsider",
                        "length": "short",
                        "topic": "通勤",
                        "direction": "先说下班遇到晚霞很值，再想到一天终于松下来。",
                        "parts": [
                            {"length": "short", "direction": "下班能撞见晚霞已经很难得。"},
                            {"length": "short", "direction": "接着说这一刻像是替一天收了尾。"},
                        ],
                    },
                    {
                        "audience_role": "insider",
                        "length": "short",
                        "topic": "豆浆",
                        "direction": "聊热豆浆和夜色，但超过整帖多段评论配额后只保留单段。",
                        "parts": [
                            {"length": "short", "direction": "热豆浆和晚风听着很搭。"},
                            {"length": "short", "direction": "又说走到楼下刚好天黑。"},
                        ],
                    },
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "日常",
                        "direction": "路人只回两个字。",
                        "parts": [
                            {"length": "tiny", "direction": "好看。"},
                            {"length": "tiny", "direction": "真好看。"},
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        )

        draft = parse_engagement_plan(raw, guardrails)
        self.assertEqual(len(draft.comments[0].part_directions()), MAX_COMMENT_PARTS)
        self.assertEqual(len(draft.comments[1].part_directions()), 2)
        self.assertEqual(len(draft.comments[2].part_directions()), 1)
        self.assertEqual(len(draft.comments[3].part_directions()), 1)
        self.assertEqual(
            sum(
                len(comment.part_directions()) > 1
                for comment in draft.comments
            ),
            MAX_MULTIPART_COMMENTS,
        )

    def test_parser_keeps_one_insider_and_limits_passerby_to_one(self) -> None:
        guardrails = evaluate_post_guardrails(_post("周末去公园散步，路边的花开了。"))
        raw = json.dumps(
            {
                "like_count": 3,
                "comments": [
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "散步",
                        "direction": "路人甲只回一句好看。",
                    },
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "散步",
                        "direction": "路人乙只回一句不知道啊。",
                    },
                    {
                        "audience_role": "outsider",
                        "length": "short",
                        "topic": "散步",
                        "direction": "圈外人说今天天气看着很舒服。",
                    },
                ],
            },
            ensure_ascii=False,
        )
        draft = parse_engagement_plan(raw, guardrails)
        self.assertTrue(any(item.audience_role == "insider" for item in draft.comments))
        self.assertLessEqual(
            sum(item.audience_role == "passerby" for item in draft.comments),
            1,
        )

    def test_fallback_plan_is_conservative(self) -> None:
        guardrails = evaluate_post_guardrails(_post("普通的一条朋友圈"))
        draft = fallback_engagement_plan(
            guardrails,
            rng=random.Random(3),
        )
        self.assertGreaterEqual(draft.like_count, 1)
        self.assertLessEqual(draft.like_count, min(10, guardrails.max_likes))
        self.assertEqual(draft.comments, ())


if __name__ == "__main__":
    unittest.main()
