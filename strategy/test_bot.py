#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自测：不联网、不下单。用假客户端验证策略与风控逻辑。运行：python3 test_bot.py"""

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main as botmod
from main import (DEFAULT_CONFIG, Logger, PredictedClient, State, SteadyBot,
                  compute_qty, dec_str, exposure_of_positions, parse_yes_price,
                  pick_side, positions_to_stop_loss, round_open_budget,
                  slug_of_symbol, symbol_for_side)

PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'通过' if cond else '失败'}: {name}" + (f"（{detail}）" if detail else ""))


NOW = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)


def odds_payload(yes_price, label="Yes", closed=False, age_seconds=60, jitter="0"):
    pts = []
    base = Decimal(str(yes_price))
    for i in range(15):
        p = base + (Decimal(jitter) if i % 2 else Decimal(0))
        at = (NOW - timedelta(seconds=age_seconds + (14 - i) * 300)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append({"at": at, "price": str(p)})
    return {"window": "1d", "source": "test", "as_of": NOW.isoformat(),
            "lines": [{"label": label, "name": "测试市场", "closed": closed, "points": pts}]}


class FakeClient(PredictedClient):
    """假客户端：只读接口返回构造数据，place_order 走父类 dry-run 记录。"""

    def __init__(self, assets, odds_by_slug, account=None, positions=None, fills=None):
        super().__init__("https://predicted.gg", "test-key-123456", True, Logger())
        self._assets = assets
        self._odds = odds_by_slug
        self._account = account or {"equity": "100000"}
        self._positions = positions or []
        self._fills = fills or []

    def get_status(self):
        return {"classes": [{"asset_class": "prediction", "open": True, "state": "open"}]}

    def list_prediction_assets(self, limit):
        return {"items": self._assets[:limit], "has_more": False}

    def get_odds(self, slug, window):
        return self._odds[slug]

    def get_account(self):
        return self._account

    def get_positions(self):
        return {"items": self._positions, "as_of": NOW.isoformat()}

    def list_instruments(self, asset_class="prediction"):
        return {"items": [], "has_more": False}

    def list_fills(self):
        return {"items": self._fills, "has_more": False}


def make_bot(client, **cfg_over):
    cfg = dict(DEFAULT_CONFIG)
    cfg["commit8"] = "abcd1234"
    cfg.update(cfg_over)
    tmp = tempfile.mkdtemp()
    state = State(os.path.join(tmp, "state.json"))
    return SteadyBot(cfg, client, state, Logger()), state


def asset(slug):
    up = slug.upper().replace("-", "_")
    return {"slug": slug, "name": f"市场 {slug}", "class": "prediction",
            "symbols": [f"{up}_YES.POLYMARKET", f"{up}_NO.POLYMARKET"]}


# ---------- 纯函数 ----------
check("dec_str 去尾随零", dec_str(Decimal("2000.00")) == "2000" and dec_str(Decimal("0.910")) == "0.91")
check("parse_yes_price Yes 标签", parse_yes_price(odds_payload("0.90"))["yes_price"] == Decimal("0.90"))
check("parse_yes_price No 标签换算",
      parse_yes_price(odds_payload("0.10", label="No"))["yes_price"] == Decimal("0.90"))
check("parse_yes_price 已关闭返回 None", parse_yes_price(odds_payload("0.90", closed=True)) is None)
check("parse_yes_price 非 Yes/No 返回 None", parse_yes_price(odds_payload("0.90", label="Team A")) is None)

high = [Decimal("0.85"), Decimal("0.97")]
value = [Decimal("0.55"), Decimal("0.75")]
check("选价 高概率买 YES", pick_side(Decimal("0.90"), high, value) == ("yes", Decimal("0.90"), "high"))
check("选价 高概率买 NO", pick_side(Decimal("0.08"), high, value)[0] == "no")
check("选价 价值带", pick_side(Decimal("0.65"), high, value)[2] == "value")
check("选价 带外不买", pick_side(Decimal("0.50"), high, value) is None)
check("选价 0.99 太贵不买", pick_side(Decimal("0.99"), high, value) is None)

check("symbol_for_side", symbol_for_side(["A_YES.POLYMARKET", "A_NO.POLYMARKET"], "no") == "A_NO.POLYMARKET")
check("slug_of_symbol", slug_of_symbol("A_B_YES.POLYMARKET") == "A_B")
check("compute_qty 向下取整", compute_qty(Decimal("2000"), Decimal("0.90"), Decimal(1), Decimal(1)) == Decimal(2222))
check("compute_qty 不足最小量", compute_qty(Decimal("0.5"), Decimal("0.90"), Decimal(1), Decimal(1)) is None)
check("敞口计算含无 mark 用成本",
      exposure_of_positions([{"market_value": "100"}, {"cost_basis": "50"}]) == Decimal(150))
check("止损筛选",
      len(positions_to_stop_loss(
          [{"asset_class": "prediction", "cost_basis": "1000", "unrealized_pnl": "-600"},
           {"asset_class": "prediction", "cost_basis": "1000", "unrealized_pnl": "-100"},
           {"asset_class": "stock", "cost_basis": "1000", "unrealized_pnl": "-900"}],
          Decimal("0.5"))) == 1)

deadline = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc)
check("节奏 剩余多天摊开", round_open_budget(NOW, deadline, 0, 12, 3) == 2,
      str(round_open_budget(NOW, deadline, 0, 12, 3)))
check("节奏 临近截止补齐",
      round_open_budget(deadline - timedelta(hours=6), deadline, 4, 12, 3) == 6)
check("节奏 已达标不开", round_open_budget(NOW, deadline, 12, 12, 3) == 0)
check("节奏 过截止不开", round_open_budget(deadline + timedelta(hours=1), deadline, 0, 12, 3) == 0)

# ---------- 配置校验 ----------
try:
    make_bot(FakeClient([], {}), per_trade_pct="0.05")
    check("单笔超 3% 拒绝启动", False)
except ValueError:
    check("单笔超 3% 拒绝启动", True)
try:
    make_bot(FakeClient([], {}), max_exposure_pct="0.20")
    check("敞口超 10% 拒绝启动", False)
except ValueError:
    check("敞口超 10% 拒绝启动", True)

# ---------- 整轮 dry-run：选市场、仓位、标签 ----------
assets = [asset(f"m{i}") for i in range(6)]
odds = {f"m{i}": odds_payload(p) for i, p in
        enumerate(["0.90", "0.92", "0.08", "0.65", "0.50", "0.99"])}
client = FakeClient(assets, odds)
bot, state = make_bot(client)
result = bot.run_once(now=NOW)
orders = client.dry_run_orders
check("整轮开仓笔数受节奏约束", result["opened"] == 2, str(result))
check("全部订单带 mf1 标签", all(botmod.TAG_RE.match(o["client_order_id"]) for o in orders),
      str([o["client_order_id"] for o in orders]))
check("标签序号递增不重复", len({o["client_order_id"] for o in orders}) == len(orders))
check("只交易 prediction", all(o["asset_class"] == "prediction" for o in orders))
check("只买入开仓", all(o["side"] == "buy" and o["position_effect"] == "open" for o in orders))
check("单笔成本在权益 1%–3%",
      all(Decimal("1000") <= Decimal(o["qty"]) * Decimal("0.97") and
          Decimal(o["qty"]) * Decimal("0.85") <= Decimal("3000") for o in orders),
      str([(o["symbol"], o["qty"]) for o in orders]))
check("限价带滑点封顶且不超 0.99",
      all(Decimal(o["limit_price"]) <= Decimal("0.99") for o in orders))
check("金额价格为字符串", all(isinstance(o["qty"], str) and isinstance(o["limit_price"], str)
                              for o in orders))
check("dry-run 未真实发单（仅记录）", len(orders) == result["opened"])

# ---------- 过滤：过期行情 / 剧烈波动 / 已持有 ----------
assets2 = [asset("stale"), asset("wild"), asset("held"), asset("good")]
odds2 = {"stale": odds_payload("0.90", age_seconds=7200),
         "wild": odds_payload("0.90", jitter="0.20"),
         "held": odds_payload("0.90"),
         "good": odds_payload("0.90")}
pos_held = [{"symbol": "HELD_YES.POLYMARKET", "asset_class": "prediction", "qty": "100",
             "avg_cost": "0.9", "cost_basis": "90", "market_value": "91",
             "unrealized_pnl": "1"}]
client2 = FakeClient(assets2, odds2, positions=pos_held)
bot2, _ = make_bot(client2)
bot2.run_once(now=NOW)
syms = [o["symbol"] for o in client2.dry_run_orders]
check("过期/剧烈波动/已持有市场被过滤", syms == ["GOOD_YES.POLYMARKET"], str(syms))

# ---------- 敞口上限 ----------
big_pos = [{"symbol": f"BIG{i}_YES.POLYMARKET", "asset_class": "prediction", "qty": "1000",
            "avg_cost": "0.9", "cost_basis": "900", "market_value": "9500",
            "unrealized_pnl": "10"} for i in range(1)]  # 敞口 9500 = 9.5% 权益
client3 = FakeClient([asset("good")], {"good": odds_payload("0.90")}, positions=big_pos)
bot3, _ = make_bot(client3)
r3 = bot3.run_once(now=NOW)
check("敞口接近 10% 时不开新仓", r3["opened"] == 0 and r3["reason"] == "exposure_full", str(r3))

# ---------- 日亏损停机 ----------
client4 = FakeClient([asset("good")], {"good": odds_payload("0.90")},
                     account={"equity": "100000"})
bot4, state4 = make_bot(client4)
bot4.run_once(now=NOW)  # 建立当日起始权益 100000
client4._account = {"equity": "98900"}  # 日亏 1.1%
client4.dry_run_orders.clear()
r4 = bot4.run_once(now=NOW + timedelta(hours=1))
check("日亏损达 1% 停开新仓", r4["halted"] and r4["opened"] == 0 and not client4.dry_run_orders,
      str(r4))

# ---------- 单市场止损 ----------
losing = [{"symbol": "LOSE_YES.POLYMARKET", "asset_class": "prediction", "qty": "2222",
           "avg_cost": "0.9", "cost_basis": "2000", "market_value": "800",
           "unrealized_pnl": "-1200"}]
client5 = FakeClient([], {}, positions=losing)
bot5, _ = make_bot(client5)
r5 = bot5.run_once(now=NOW)
o5 = client5.dry_run_orders
check("单市场亏 60% 触发止损平仓",
      r5["stopped"] == 1 and o5[0]["side"] == "sell"
      and o5[0]["position_effect"] == "close" and o5[0]["qty"] == "2222"
      and botmod.TAG_RE.match(o5[0]["client_order_id"]), str(o5))

# ---------- 日志脱敏 ----------
log = Logger(secrets=["sk-secret-key-abcdef"])
check("日志脱敏打码密钥", "sk-secret-key-abcdef" not in log._scrub("key=sk-secret-key-abcdef"))
check("日志脱敏打码 Bearer", "abc123" not in log._scrub("Authorization: Bearer abc123"))

print(f"\n自测完成：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    print("失败项：", FAIL)
    sys.exit(1)
