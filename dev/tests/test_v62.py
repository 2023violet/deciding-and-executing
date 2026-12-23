#!/usr/bin/env python3
"""6.2：授权执行模式。范围内的计划改动由 Agent 登记，超出范围必须由用户确认。"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import DE, write  # noqa: E402
from test_de import CARD, RETRO, Base, read_json, steps  # noqa: E402
sys.path.insert(0, os.path.dirname(DE))
import de  # noqa: E402

OK = [sys.executable, "-c", "pass"]
NEW = {"id": 3, "title": "补充", "done_when": "完成", "verify": "看结果", "covers": [2]}


def base_steps(over=None):
    argv = {"verify_cmd": None, "verify_argv": OK}
    return steps({1: dict((over or {}).get(1, {})), 2: dict(argv, **(over or {}).get(2, {}))})


class Delegated(Base):
    def setUp(self):
        super().setUp()
        self.set_card()
        self.set_plan(st=base_steps())
        self.confirm("gate", "AB", "--delegate")

    def change(self, st, note="拆小步骤"):
        self.set_plan(st=st)
        return self.de("gate", "B", "--note", note)

    def assertNeedsUser(self, result, text):
        code, d = result
        self.assertEqual(code, 3, d)
        self.assertTrue(d.get("needs_confirmation"), d)
        self.assertTrue(d["next"].get("needs_user"), d)
        self.assertIn(text, "；".join(d["preview"]["超出授权，需要用户确认"]))


class TestWithinDelegation(Delegated):
    def test_change_is_registered_without_user(self):
        self.set_plan(st=base_steps() + [NEW])
        code, d = self.de("status")
        self.assertEqual(d["stage"], "plan")
        self.assertIn("--note", d["next"]["cmd"])
        self.assertNotIn("needs_user", d["next"])
        code, d = self.de("gate", "B")                      # 没写说明不登记
        self.assertEqual(code, 2, d)
        code, d = self.de("gate", "B", "--note", "补一步")
        self.assertEqual((code, d["confirmed_via"]), (0, "delegation"), d)
        self.assertEqual(self.state()["gates"]["B"]["confirmed_via"], "delegation")
        self.assertEqual(self.de("step", "1", "--status", "in_progress")[0], 0)
        info = self.de("status")[1]["delegation"]
        self.assertEqual(info, {"active": True, "self_registered_changes": 1, "needs_user": []})

    def test_unchanged_plan_is_not_logged_as_a_change(self):
        code, d = self.de("gate", "B")
        self.assertEqual((code, d.get("unchanged")), (0, True), d)
        self.assertEqual(self.state()["gates"]["D"]["changes"], [])

    def test_changes_are_shown_at_review_and_kept_in_record(self):
        self.assertEqual(self.change(base_steps({1: {"done_when": "3 份记录"}}), "样本不够")[0], 0)
        self.de("step", "1", "--status", "in_progress")
        self.assertEqual(self.de("step", "1", "--status", "done", "--evidence", "记录")[0], 0)
        self.de("step", "2", "--status", "in_progress")
        self.assertEqual(self.de("step", "2", "--status", "done")[0], 0)
        code, d = self.de("review", "--verdict", "pass")
        self.assertEqual((code, d.get("needs_confirmation")), (3, True), d)      # 审查结论仍由用户确认
        shown = str(d["preview"]["授权期间的计划改动（未经你逐次确认）"])
        self.assertIn("样本不够", shown)
        self.assertIn("3 份记录", shown)
        self.confirm("review", "--verdict", "pass")
        write(self.d, ".decision/retro.md", RETRO)
        code, d = self.de("archive", "--apply")
        self.assertEqual(code, 0, d)
        with open(os.path.join(self.d, read_json(self.p("ARCHIVED"))["record"]), encoding="utf-8") as f:
            self.assertIn("自行登记了 1 次计划改动", f.read())


class TestBeyondDelegation(Delegated):
    def test_structural_limits(self):
        cases = [
            ("不可逆步骤", base_steps() + [dict(NEW, irreversible=True)]),
            ("删掉或替换", base_steps({2: {"verify_argv": [sys.executable, "-c", "1"]}})),
            ("不再对应原来的成功标准", base_steps({2: {"covers": []}}) + [NEW]),
            ("风险提示", base_steps() + [dict(NEW, verify_argv=["git", "push"])]),
            ("成功标准 [1]", base_steps({1: {"covers": [2]}})),
            ("关键假设 A1", base_steps({1: {"tests_assumption": None}})),
            ("超过 1.5 倍", base_steps({1: {"estimate_h": 9}})),
        ]
        for text, st in cases:
            with self.subTest(text):
                self.assertNeedsUser(self.change(st), text)
        self.assertEqual(self.de("step", "1", "--status", "in_progress")[0], 3)      # 未确认前不能执行

    def test_small_changes_cannot_add_up(self):
        self.assertEqual(self.change(base_steps({1: {"estimate_h": 7}}))[0], 0)
        self.assertNeedsUser(self.change(base_steps({1: {"estimate_h": 10}})), "超过 1.5 倍")

    def test_user_confirmation_moves_the_baseline(self):
        st = base_steps({1: {"estimate_h": 9}})
        self.set_plan(st=st)
        self.confirm("gate", "B")
        self.assertEqual(self.change(st + [NEW])[0], 0)

    def test_deadline(self):
        """期限到了要找用户。改期限会让授权失效，所以直接用过期的期限调用判断函数。"""
        plan = dict(self.plan(), steps=base_steps())
        d = self.state()["gates"]["D"]
        ci = {"deadline": dt.date.today(), "action": "停止开发"}
        self.assertIn("止损期限", "；".join(de.delegation_blocks(plan, ci, d)))
        ci["deadline"] += dt.timedelta(days=1)
        self.assertEqual(de.delegation_blocks(plan, ci, d), [])

    def test_failed_assumption_and_repeated_escalation(self):
        for _ in range(2):
            self.de("fail", "1", "--note", "没人付费")
        st = base_steps({1: {"title": "换一批访谈"}})
        self.set_plan(st=st)
        self.assertEqual(self.de("replan", "1", "--note", "换人")[0], 0)
        self.assertNeedsUser(self.de("gate", "B", "--note", "换人"), "方向可能不成立")
        self.confirm("gate", "B")                            # 用户确认后重新累计
        for n in range(3):
            for _ in range(2):
                self.de("fail", "2", "--note", "失败")
            st = base_steps({1: {"title": "换一批访谈"}, 2: {"title": "测试 %d" % n}})
            self.set_plan(st=st)
            self.assertEqual(self.de("replan", "2", "--note", "换做法")[0], 0)
            result = self.de("gate", "B", "--note", "换做法")
            if n < 2:
                self.assertEqual(result[0], 0, result)
        self.assertNeedsUser(result, "累计升级 3 次")


class TestDelegationScope(Delegated):
    def test_card_change_ends_delegation(self):
        self.set_card(CARD.replace("至少 3 家付费", "至少 1 家付费"))
        code, d = self.de("gate", "B", "--note", "x")
        self.assertEqual(code, 3, d)
        self.assertNotIn("confirmed_via", d)
        self.assertIn("AB --delegate", self.de("status")[1]["next"]["cmd"])
        self.confirm("gate", "AB")                           # 不带 --delegate 就不再授权
        self.assertNotIn("D", self.state()["gates"])

    def test_irreversible_start_and_waive_still_ask(self):
        self.set_plan(st=base_steps({1: {"irreversible": True}}))
        self.confirm("gate", "B")
        code, d = self.de("step", "1", "--status", "in_progress")
        self.assertEqual((code, d.get("needs_confirmation")), (3, True), d)
        for _ in range(2):
            self.de("fail", "2", "--note", "失败")
        code, d = self.de("replan", "2", "--note", "x", "--waive", "临时故障")
        self.assertEqual((code, d.get("needs_confirmation")), (3, True), d)

    def test_revoke_requires_user_to_confirm_self_registered_plan(self):
        self.assertEqual(self.change(base_steps() + [NEW])[0], 0)
        self.assertEqual(self.de("gate", "revoke")[0], 0)
        d = self.de("status")[1]
        self.assertEqual((d["stage"], d["delegation"]["active"]), ("plan", False))
        code, d = self.de("gate", "B", "--note", "x")
        self.assertEqual((code, d.get("needs_confirmation")), (3, True), d)
        self.assertEqual(self.de("gate", "revoke")[0], 2)

    def test_brief_and_handoff_show_delegation(self):
        self.change(base_steps() + [NEW])
        code, d = self.de("handoff", "--json")
        self.assertEqual(d["delegated_changes"][0]["note"], "拆小步骤")
        self.assertTrue(d["delegation"]["active"])


class TestWithoutDelegation(Base):
    def test_default_behaviour_unchanged(self):
        self.ready()
        self.assertFalse(self.de("status")[1]["delegation"]["active"])
        self.set_plan(st=steps({1: {"title": "改名"}}))
        code, d = self.de("gate", "B", "--note", "x")
        self.assertEqual((code, d.get("needs_confirmation")), (3, True), d)

    def test_token_without_delegate_cannot_grant(self):
        self.set_card()
        self.set_plan()
        token = self.de("gate", "AB")[1]["token"]
        code, d = self.de("gate", "AB", "--delegate", "--confirm", token)
        self.assertEqual(code, 3, d)
        self.assertNotIn("D", self.state().get("gates", {}))
        preview = self.de("gate", "AB", "--delegate")[1]["preview"]
        self.assertIn("授权执行", preview)

    def test_high_risk_refuses(self):
        self.set_card()
        self.set_plan(risk="high")
        for which in ("AB", "B", "A"):
            self.assertEqual(self.de("gate", which, "--delegate")[0], 2)


if __name__ == "__main__":
    unittest.main()
