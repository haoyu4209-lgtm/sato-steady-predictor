#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
predicted.gg 预测市场模拟盘稳健策略机器人（make.fun 免费题）。

接口依据官方文档核对（2026-12-28）：
- https://predicted.gg/docs 、https://predicted.gg/skill.md
- https://predicted.gg/openapi.json（servers[0].url = https://predicted.gg）
- 只读实测：GET /v1/status、/v1/taxonomy、/v1/assets?class=prediction、
  /v1/assets/prediction/<slug>/odds 均无需 key 可访问；
  GET /v1/instruments 无 key 返回 unauthorized（需 Bearer key）。
- https://api.predicted.gg/v1/status 同样返回 200，两个基址都通；
  默认用文档基址 https://predicted.gg，可用配置 base_url 切换。

策略（见 ../策略与计划.md）：MPPM gamma=10，偏好稳健低波动。
- 只交易 asset_class=prediction 的二元合约，无杠杆，只做多买入（buy open）。
- 单笔目标权益 1%–3%（默认 2%），总敞口 ≤ 权益 10%，远低于平台单笔 25% 硬顶。
- 选价：高概率带 0.85–0.97 为主，价值带 0.55–0.75 少量（每轮至多 1 笔）。
- 风控：单市场浮亏达成本 50% 止损平仓；日亏损达权益 1% 当日停开新仓
  （止损平仓仍执行）；不追单、不加倍、每市场只持一方向。
- 节奏：按窗口截止时间与已成交 fills 推算每轮开仓上限，确保窗口内 ≥10 fills。
- 全部订单 client_order_id 带标签 mf1.<commit8>.<n>（commit8 可配置，n 持久递增）。
- dry-run 默认开启：只读查市场、打印拟下单，绝不发 POST /v1/orders。
- API key 只从环境变量或 600 权限文件读取，日志脱敏，绝不写死、绝不打印全文。

仅用 Python 标准库。金额与价格一律用 Decimal，发送时转十进制字符串
（官方规则：金额价格是十进制字符串，不是 JSON 数字）。
"""

import argparse
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

# ---------------------------------------------------------------- 配置

DEFAULT_CONFIG = {
    # 接口基址：官方文档为 https://predicted.gg；api.predicted.gg 实测亦通，可切换。
    "base_url": "https://predicted.gg",
    # 订单标签 mf1.<commit8>.<n> 中的 commit8，绑定仓库后填真实提交前 8 位。
    "commit8": "00000000",
    # dry-run 默认开启；实盘必须显式 --live 且配置里 dry_run=false 双重确认。
    "dry_run": True,
    # 仓位与风控（比例均为占权益份额）
    "per_trade_pct": "0.02",        # 单笔目标 2%（允许 1%–3%，超范围拒绝启动）
    "max_exposure_pct": "0.10",     # 总敞口上限 10%
    "daily_loss_stop_pct": "0.01",  # 日亏损 1% 停开新仓
    "position_stop_loss_pct": "0.50",  # 单市场浮亏达成本 50% 止损
    "hard_single_cap_pct": "0.25",  # 平台单笔硬顶 25%，本地再校验一道
    # 选价带
    "high_band": ["0.85", "0.97"],  # 高概率带
    "value_band": ["0.55", "0.75"],  # 价值带
    "value_max_per_round": 1,       # 每轮价值带至多几笔
    "max_new_per_round": 3,         # 每轮至多新开几笔（节奏逻辑还会再收紧）
    "max_positions": 8,             # 最多同时持有几个市场
    # 行情新鲜度与波动过滤
    "odds_window": "1d",
    "max_quote_age_seconds": 1800,  # 最新价格点超过 30 分钟视为过期
    "max_recent_range": "0.15",     # 近端价格极差超过 0.15 视为剧烈波动，避开
    "recent_points": 12,            # 极差计算取最近多少个价格点（约 1 小时）
    "markets_scan_limit": 60,       # 每轮扫描多少个 prediction 市场
    # 下单方式：limit 带滑点封顶保护价格；market 更易成交但价格不可控。
    "order_type": "limit",
    "limit_slippage_pct": "0.01",   # 限价 = 当前价 * (1+1%)，且不超 0.99
    "time_in_force": "day",
    # 节奏：窗口截止（UTC）。2027-01-03 07:47 北京时间 = 2027-01-02T23:47:00Z
    "window_deadline_utc": "2027-01-02T23:47:00Z",
    "target_fills": 12,             # 目标 fills（门槛 10，留 2 笔余量）
    # dry-run 且无 key 时的模拟权益（模拟盘起始资金 10 万）
    "simulated_equity": "100000",
    # 状态文件（序号、当日起始权益、停机标志）；相对路径按本文件所在目录解析
    "state_file": "state.json",
    # API key 文件路径（须 600 权限）；为空则只读环境变量
    "api_key_file": "",
    "request_timeout_seconds": 20,
}

TAG_RE = re.compile(r"^mf1\.[A-Za-z0-9]{8}\.\d+$")
CLIENT_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")  # 官方正则


def D(x):
    """转 Decimal；None 或空串返回 None。"""
    if x is None or x == "":
        return None
    return Decimal(str(x))


def dec_str(x):
    """Decimal 转十进制字符串（官方要求金额价格为字符串），去掉多余尾随零。"""
    return format(x.normalize(), "f")


# ---------------------------------------------------------------- 日志（脱敏）

class Logger:
    def __init__(self, secrets=()):
        self._secrets = [s for s in secrets if s]

    def _scrub(self, text):
        for s in self._secrets:
            if s and s in text:
                text = text.replace(s, mask_secret(s))
        # 兜底：任何 Bearer 后面的令牌一律打码
        text = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***", text)
        return text

    def log(self, level, msg):
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(self._scrub(f"[{ts}] [{level}] {msg}"), flush=True)

    def info(self, msg):
        self.log("INFO", msg)

    def warn(self, msg):
        self.log("WARN", msg)

    def error(self, msg):
        self.log("ERROR", msg)


def mask_secret(s):
    if not s:
        return "(无)"
    if len(s) <= 6:
        return "***"
    return f"{s[:4]}***{s[-2:]}(长{len(s)})"


# ---------------------------------------------------------------- API 客户端

class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class PredictedClient:
    """predicted.gg REST 客户端。dry-run 时 place_order 只记录不发送。"""

    def __init__(self, base_url, api_key, dry_run, logger, timeout=20):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""
        self.dry_run = dry_run
        self.logger = logger
        self.timeout = timeout
        self.dry_run_orders = []  # dry-run 拟下单记录，供自测断言

    def _request(self, method, path, params=None, body=None, need_key=False):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json", "User-Agent": "mf1-steady-bot/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        elif need_key:
            raise ApiError(0, "no_api_key", f"{method} {path} 需要 API key，但未配置")
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        # 429/503 按官方规则等 Retry-After 秒后重试（封顶 60 秒，最多 2 次）
        for attempt in range(3):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    payload = {}
                if e.code in (429, 503) and attempt < 2:
                    wait = min(int(e.headers.get("Retry-After") or 5), 60)
                    self.logger.warn(f"{method} {path} 返回 {e.code}，等 {wait} 秒重试")
                    time.sleep(wait)
                    continue
                raise ApiError(e.code, payload.get("code", "http_error"),
                               payload.get("message", raw[:200]),
                               payload.get("details"))
            except urllib.error.URLError as e:
                raise ApiError(0, "network_error", str(e.reason))

    # ---- 只读接口（已按官方文档核对）----
    def get_status(self):
        return self._request("GET", "/v1/status")

    def list_prediction_assets(self, limit):
        """GET /v1/assets?class=prediction —— 公开接口，返回 slug 与 symbols。"""
        return self._request("GET", "/v1/assets",
                             params={"class": "prediction", "limit": limit})

    def get_odds(self, slug, window):
        """GET /v1/assets/prediction/<slug>/odds —— 公开接口，lines[0] 为该市场自身。"""
        slug_q = urllib.parse.quote(slug, safe="")
        return self._request("GET", f"/v1/assets/prediction/{slug_q}/odds",
                             params={"window": window})

    def get_account(self):
        """GET /v1/account —— 需 key。"""
        return self._request("GET", "/v1/account", need_key=True)

    def get_positions(self):
        """GET /v1/positions —— 需 key。"""
        return self._request("GET", "/v1/positions", need_key=True)

    def list_instruments(self, asset_class="prediction"):
        """GET /v1/instruments —— 需 key（无 key 实测 unauthorized）。"""
        return self._request("GET", "/v1/instruments",
                             params={"asset_class": asset_class, "limit": 500},
                             need_key=True)

    def list_fills(self):
        """GET /v1/fills —— 需 key，用于统计已成交笔数。"""
        return self._request("GET", "/v1/fills", params={"limit": 500}, need_key=True)

    # ---- 下单 ----
    def place_order(self, order):
        """POST /v1/orders。dry-run 时只记录并返回模拟回执，绝不联网下单。"""
        if self.dry_run:
            self.dry_run_orders.append(dict(order))
            self.logger.info(f"[dry-run] 拟下单（未发送）: {json.dumps(order, ensure_ascii=False)}")
            return {"order": {"id": "dry-run", "client_order_id": order["client_order_id"],
                              "status": "dry_run"}, "receipt": None}
        return self._request("POST", "/v1/orders", body=order, need_key=True)


# ---------------------------------------------------------------- 状态持久化

class State:
    """持久化：订单序号、当日起始权益、停机标志、累计拟下单数。"""

    def __init__(self, path):
        self.path = path
        self.data = {"seq": 0, "day": None, "day_start_equity": None,
                     "halted_day": None, "orders_sent": 0}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def next_tag(self, commit8):
        self.data["seq"] += 1
        tag = f"mf1.{commit8}.{self.data['seq']}"
        assert TAG_RE.match(tag) and CLIENT_ORDER_ID_RE.match(tag), tag
        self.save()  # 先落盘再下单，崩溃重启也不会重用序号（幂等键不冲突）
        return tag


# ---------------------------------------------------------------- 策略核心（纯函数，便于自测）

def parse_yes_price(odds_payload):
    """
    从 odds 响应解析 YES 概率与质量指标。
    lines[0] 是该市场自身，points 为第一个 outcome 的概率（0–1），
    label 标明该 outcome（如 "Yes"）。label 不是 Yes 时按 1-p 换算并标注。
    返回 dict 或 None（无数据/已关闭）。
    """
    lines = odds_payload.get("lines") or []
    if not lines:
        return None
    line = lines[0]
    if line.get("closed"):
        return None
    points = line.get("points") or []
    if not points:
        return None
    prices = [D(p["price"]) for p in points]
    label = (line.get("label") or "").strip().lower()
    last = prices[-1]
    yes = last if label == "yes" else (Decimal(1) - last if label == "no" else None)
    if yes is None:
        return None  # outcome 不是 Yes/No（如比赛双方），无法判定方向，跳过
    return {
        "yes_price": yes,
        "last_at": points[-1].get("at"),
        "recent_prices": prices,
        "label": line.get("label"),
    }


def quote_age_seconds(last_at, now):
    if not last_at:
        return None
    try:
        ts = datetime.fromisoformat(last_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (now - ts).total_seconds()


def pick_side(yes_price, high_band, value_band):
    """
    按价格带决定买哪个方向。返回 (side, price, band) 或 None。
    side 为 'yes'/'no'；NO 价格按 1-yes 近似（待核对：盘口价差会使实际成交价偏离）。
    """
    no_price = Decimal(1) - yes_price
    for side, price in (("yes", yes_price), ("no", no_price)):
        if high_band[0] <= price <= high_band[1]:
            return side, price, "high"
    for side, price in (("yes", yes_price), ("no", no_price)):
        if value_band[0] <= price <= value_band[1]:
            return side, price, "value"
    return None


def symbol_for_side(symbols, side):
    """从 assets 的 symbols 里挑对应方向的合约代码（后缀 _YES./_NO.）。"""
    suffix = f"_{side.upper()}."
    for s in symbols or []:
        if suffix in s:
            return s
    return None


def slug_of_symbol(symbol):
    """由合约代码粗略还原市场标识，用于'每市场一方向'去重（去掉方向与场馆后缀）。"""
    base = symbol.split(".")[0]
    for suf in ("_YES", "_NO"):
        if base.endswith(suf):
            base = base[: -len(suf)]
    return base


def compute_qty(target_notional, price, qty_increment, min_qty):
    """按目标金额与价格算合约数，向下取整到 qty_increment；不足 min_qty 返回 None。"""
    if price <= 0:
        return None
    raw = target_notional / price
    steps = (raw / qty_increment).to_integral_value(rounding=ROUND_DOWN)
    qty = steps * qty_increment
    if qty < min_qty or qty <= 0:
        return None
    return qty


def exposure_of_positions(positions):
    """总敞口 = 持仓市值绝对值之和；无 mark 时用成本（与官方 equity 口径一致）。"""
    total = Decimal(0)
    for p in positions:
        mv = D(p.get("market_value"))
        if mv is None:
            mv = D(p.get("cost_basis")) or Decimal(0)
        total += abs(mv)
    return total


def positions_to_stop_loss(positions, stop_pct):
    """浮亏达成本 stop_pct 的 prediction 持仓（只平自己该管的）。"""
    out = []
    for p in positions:
        if p.get("asset_class") != "prediction":
            continue
        cost = D(p.get("cost_basis"))
        pnl = D(p.get("unrealized_pnl"))
        if cost is None or pnl is None or cost <= 0:
            continue  # 无 mark 不乱平，等有标记价再判断
        if pnl <= -stop_pct * cost:
            out.append(p)
    return out


def round_open_budget(now, deadline, fills_so_far, target_fills, max_new_per_round):
    """
    节奏控制：还差多少 fills、还剩多少天，推算本轮最多新开几笔。
    临近截止（<12 小时）放宽到一次补齐；平时摊开，避免一口气打满敞口。
    """
    remaining = target_fills - fills_so_far
    if remaining <= 0:
        return 0
    seconds_left = (deadline - now).total_seconds()
    if seconds_left <= 0:
        return 0
    if seconds_left < 12 * 3600:
        return min(remaining, max_new_per_round * 2)
    days_left = max(seconds_left / 86400, 0.5)
    per_day = -(-remaining // int(days_left + 0.999))  # ceil
    return max(1, min(per_day, max_new_per_round, remaining))


# ---------------------------------------------------------------- 机器人

class SteadyBot:
    def __init__(self, cfg, client, state, logger):
        self.cfg = cfg
        self.client = client
        self.state = state
        self.logger = logger
        self._validate_config()

    def _validate_config(self):
        cfg = self.cfg
        per = D(cfg["per_trade_pct"])
        if not (Decimal("0.01") <= per <= Decimal("0.03")):
            raise ValueError(f"per_trade_pct 必须在 1%–3% 之间，当前 {per}")
        if D(cfg["max_exposure_pct"]) > Decimal("0.10"):
            raise ValueError("max_exposure_pct 不得超过 10%")
        if not re.fullmatch(r"[A-Za-z0-9]{8}", cfg["commit8"]):
            raise ValueError("commit8 必须是 8 位字母数字")
        if cfg["order_type"] not in ("limit", "market"):
            raise ValueError("order_type 只能是 limit 或 market")

    # ---- 账户与持仓（dry-run 无 key 时用模拟值并明确标注）----
    def load_account_and_positions(self):
        if self.client.api_key:
            account = self.client.get_account()
            positions = (self.client.get_positions() or {}).get("items", [])
            return D(account["equity"]), positions, False
        if not self.client.dry_run:
            raise ApiError(0, "no_api_key", "实盘模式必须配置 API key")
        self.logger.warn("dry-run 且无 API key：权益用模拟值、持仓按空仓处理（仅演练选市场与仓位）")
        return D(self.cfg["simulated_equity"]), [], True

    def count_fills(self):
        if not self.client.api_key:
            return 0
        try:
            fills = (self.client.list_fills() or {}).get("items", [])
            return len([f for f in fills if f.get("asset_class") == "prediction"])
        except ApiError as e:
            self.logger.warn(f"统计 fills 失败（{e.code}），本轮按 0 处理，节奏可能偏快")
            return 0

    def instrument_rules(self):
        """symbol -> (qty_increment, min_qty, price_increment)。无 key 时返回空，用默认值。"""
        if not self.client.api_key:
            return {}
        try:
            items = (self.client.list_instruments() or {}).get("items", [])
        except ApiError as e:
            self.logger.warn(f"拉取 instruments 失败（{e.code}），数量步进用默认值 1")
            return {}
        rules = {}
        for it in items:
            rules[it["symbol"]] = (
                D(it.get("qty_increment")) or Decimal(1),
                D(it.get("min_qty")) or Decimal(1),
                D(it.get("price_increment")) or Decimal("0.001"),
            )
        return rules

    # ---- 日亏损停机 ----
    def check_daily_halt(self, equity, now):
        today = now.strftime("%Y-%m-%d")
        st = self.state.data
        if st.get("day") != today:
            st["day"] = today
            st["day_start_equity"] = str(equity)
            if st.get("halted_day") != today:
                st["halted_day"] = None
            self.state.save()
            self.logger.info(f"新交易日 {today}，当日起始权益 {equity}")
        start = D(st.get("day_start_equity")) or equity
        loss_pct = (start - equity) / start if start > 0 else Decimal(0)
        if loss_pct >= D(self.cfg["daily_loss_stop_pct"]):
            if st.get("halted_day") != today:
                st["halted_day"] = today
                self.state.save()
            self.logger.warn(
                f"日亏损 {loss_pct * 100:.2f}% 达 {D(self.cfg['daily_loss_stop_pct']) * 100}% 上限，"
                "今日停开新仓（止损平仓仍执行）")
            return True
        return st.get("halted_day") == today

    # ---- 止损平仓 ----
    def run_stop_losses(self, positions):
        sent = 0
        for p in positions_to_stop_loss(positions, D(self.cfg["position_stop_loss_pct"])):
            qty = D(p["qty"])
            side = "sell" if qty > 0 else "buy"  # 平仓方向与持仓相反
            order = {
                "client_order_id": self.state.next_tag(self.cfg["commit8"]),
                "symbol": p["symbol"],
                "asset_class": "prediction",
                "side": side,
                "qty": dec_str(abs(qty)),  # 官方要求：平仓 qty 用 positions 给的精确值
                "type": "market",
                "time_in_force": self.cfg["time_in_force"],
                "position_effect": "close",
            }
            self.logger.warn(
                f"止损平仓 {p['symbol']} qty={order['qty']} "
                f"成本={p.get('cost_basis')} 浮盈亏={p.get('unrealized_pnl')}")
            self._send(order)
            sent += 1
        return sent

    def _send(self, order):
        """发单；限价单因 volume_cap 被拒且给了 max_qty 时，按 max_qty 重发一次（新标签）。"""
        try:
            resp = self.client.place_order(order)
            self.state.data["orders_sent"] += 1
            self.state.save()
            return resp
        except ApiError as e:
            max_qty = D((e.details or {}).get("max_qty"))
            if e.code in ("volume_cap", "size_cap") and max_qty and max_qty > 0 \
                    and D(order.get("qty", "0")) > max_qty:
                retry = dict(order)
                retry["qty"] = dec_str(max_qty)
                retry["client_order_id"] = self.state.next_tag(self.cfg["commit8"])
                self.logger.warn(f"订单被 {e.code} 拒绝，按 details.max_qty={max_qty} 缩量重发")
                resp = self.client.place_order(retry)
                self.state.data["orders_sent"] += 1
                self.state.save()
                return resp
            self.logger.error(f"下单失败 {order['client_order_id']}: {e}")
            return None

    # ---- 选市场 ----
    def scan_candidates(self, held_market_keys, now):
        cfg = self.cfg
        high = [D(x) for x in cfg["high_band"]]
        value = [D(x) for x in cfg["value_band"]]
        assets = (self.client.list_prediction_assets(cfg["markets_scan_limit"]) or {}).get("items", [])
        candidates = []
        for asset in assets:
            slug = asset.get("slug")
            symbols = asset.get("symbols") or []
            if not slug or not symbols:
                continue
            if any(slug_of_symbol(s) in held_market_keys for s in symbols):
                continue  # 每市场只持一方向，已持有则不再开
            try:
                odds = self.client.get_odds(slug, cfg["odds_window"])
            except ApiError as e:
                self.logger.warn(f"查 {slug} 赔率失败（{e.code}），跳过")
                continue
            parsed = parse_yes_price(odds)
            if not parsed:
                continue
            age = quote_age_seconds(parsed["last_at"], now)
            if age is None or age > cfg["max_quote_age_seconds"]:
                continue  # 行情过期，避开
            recent = parsed["recent_prices"][-cfg["recent_points"]:]
            if recent and (max(recent) - min(recent)) > D(cfg["max_recent_range"]):
                continue  # 近端剧烈波动，避开
            picked = pick_side(parsed["yes_price"], high, value)
            if not picked:
                continue
            side, price, band = picked
            symbol = symbol_for_side(symbols, side)
            if not symbol:
                continue
            candidates.append({
                "slug": slug, "name": asset.get("name", slug), "symbol": symbol,
                "side": side, "price": price, "band": band,
                "yes_price": parsed["yes_price"], "quote_age": int(age),
            })
        # 高概率带优先；同带内价格越接近带中段越优先（避开贴边 0.97 的薄收益）
        def rank(c):
            band_mid = Decimal("0.91") if c["band"] == "high" else Decimal("0.65")
            return (0 if c["band"] == "high" else 1, abs(c["price"] - band_mid))
        candidates.sort(key=rank)
        return candidates

    # ---- 主流程一轮 ----
    def run_once(self, now=None):
        cfg = self.cfg
        now = now or datetime.now(timezone.utc)
        mode = "dry-run" if self.client.dry_run else "实盘(模拟资金)"
        self.logger.info(f"=== 开始一轮（{mode}，基址 {self.client.base_url}）===")

        # 平台状态：prediction 类别是否开放
        try:
            status = self.client.get_status()
            pred = [c for c in status.get("classes", []) if c.get("asset_class") == "prediction"]
            if pred and not pred[0].get("open"):
                self.logger.warn(f"prediction 类别未开放（state={pred[0].get('state')}），本轮只做止损检查")
                equity, positions, _ = self.load_account_and_positions()
                self.run_stop_losses(positions)
                return {"opened": 0, "stopped": 0, "halted": True, "reason": "class_closed"}
        except ApiError as e:
            self.logger.warn(f"查 /v1/status 失败（{e.code}），继续但下单可能被拒")

        equity, positions, simulated = self.load_account_and_positions()
        pred_positions = [p for p in positions if p.get("asset_class") == "prediction"]
        other = [p for p in positions if p.get("asset_class") != "prediction"]
        if other:
            self.logger.warn(f"发现 {len(other)} 个非 prediction 持仓，本机器人不处理（题目要求只交易 prediction）")
        exposure = exposure_of_positions(pred_positions)
        self.logger.info(
            f"权益={equity} prediction持仓={len(pred_positions)} 敞口={exposure}"
            f"（占权益 {exposure / equity * 100 if equity else 0:.2f}%）"
            + (" [模拟权益]" if simulated else ""))

        stopped = self.run_stop_losses(positions)
        halted = self.check_daily_halt(equity, now)
        if halted:
            return {"opened": 0, "stopped": stopped, "halted": True, "reason": "daily_loss"}

        fills = self.count_fills()
        deadline = datetime.fromisoformat(cfg["window_deadline_utc"].replace("Z", "+00:00"))
        budget = round_open_budget(now, deadline, fills, cfg["target_fills"],
                                   cfg["max_new_per_round"])
        self.logger.info(f"已成交 fills={fills} 目标={cfg['target_fills']} 本轮最多新开={budget} 笔")
        if budget <= 0:
            return {"opened": 0, "stopped": stopped, "halted": False, "reason": "fills_done_or_deadline"}

        room = D(cfg["max_exposure_pct"]) * equity - exposure
        per_trade = D(cfg["per_trade_pct"]) * equity
        hard_cap = D(cfg["hard_single_cap_pct"]) * equity
        if room < per_trade * Decimal("0.5"):
            self.logger.info(f"剩余敞口额度 {room} 不足单笔一半，本轮不开新仓")
            return {"opened": 0, "stopped": stopped, "halted": False, "reason": "exposure_full"}
        if len(pred_positions) >= cfg["max_positions"]:
            self.logger.info("持仓市场数已达上限，本轮不开新仓")
            return {"opened": 0, "stopped": stopped, "halted": False, "reason": "max_positions"}

        held_keys = {slug_of_symbol(p["symbol"]) for p in pred_positions}
        candidates = self.scan_candidates(held_keys, now)
        self.logger.info(f"扫描完成，符合价格带候选 {len(candidates)} 个")
        for c in candidates[:10]:
            self.logger.info(
                f"  候选 [{c['band']}] {c['symbol']} 买{c['side'].upper()} "
                f"价≈{c['price']} (YES={c['yes_price']}, 行情{c['quote_age']}秒前) {c['name'][:60]}")

        rules = self.instrument_rules()
        opened = 0
        value_opened = 0
        for c in candidates:
            if opened >= budget or room < per_trade * Decimal("0.5"):
                break
            if len(pred_positions) + opened >= cfg["max_positions"]:
                break
            if c["band"] == "value" and value_opened >= cfg["value_max_per_round"]:
                continue
            notional = min(per_trade, room, hard_cap)
            qty_inc, min_qty, price_inc = rules.get(
                c["symbol"], (Decimal(1), Decimal(1), Decimal("0.001")))
            qty = compute_qty(notional, c["price"], qty_inc, min_qty)
            if qty is None:
                self.logger.warn(f"{c['symbol']} 目标金额 {notional} 不足最小数量，跳过")
                continue
            order = {
                "client_order_id": self.state.next_tag(cfg["commit8"]),
                "symbol": c["symbol"],
                "asset_class": "prediction",
                "side": "buy",
                "qty": dec_str(qty),
                "type": cfg["order_type"],
                "time_in_force": cfg["time_in_force"],
                "position_effect": "open",
            }
            if cfg["order_type"] == "limit":
                limit = c["price"] * (Decimal(1) + D(cfg["limit_slippage_pct"]))
                limit = min(limit, Decimal("0.99"))
                # 限价须为 price_increment 的整数倍，向上取整
                steps = (limit / price_inc).to_integral_value(rounding=ROUND_HALF_UP)
                order["limit_price"] = dec_str(steps * price_inc)
            est_cost = qty * c["price"]
            self.logger.info(
                f"开仓 {order['client_order_id']} {c['symbol']} qty={order['qty']} "
                f"估算成本≈{est_cost:.2f}（占权益 {est_cost / equity * 100:.2f}%）")
            if self._send(order) is not None:
                opened += 1
                room -= est_cost
                if c["band"] == "value":
                    value_opened += 1
        self.logger.info(f"=== 本轮结束：新开 {opened} 笔，止损 {stopped} 笔 ===")
        return {"opened": opened, "stopped": stopped, "halted": False, "reason": "ok"}


# ---------------------------------------------------------------- 配置与密钥加载

def load_config(path):
    cfg = dict(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def load_api_key(cfg, key_file_arg, logger):
    """环境变量优先，其次 600 权限文件。绝不从代码/配置明文读 key。"""
    for env in ("CT_API_KEY", "PREDICTED_API_KEY"):
        if os.environ.get(env):
            logger.info(f"API key 来自环境变量 {env}：{mask_secret(os.environ[env])}")
            return os.environ[env]
    path = key_file_arg or cfg.get("api_key_file") or ""
    if path:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            raise PermissionError(
                f"key 文件 {path} 权限为 {oct(mode)}，必须收紧到 600（chmod 600）后才读取")
        with open(path, "r", encoding="utf-8") as f:
            key = f.read().strip()
        logger.info(f"API key 来自文件 {path}：{mask_secret(key)}")
        return key
    logger.warn("未配置 API key（环境变量 CT_API_KEY 或 --key-file 600 文件）")
    return ""


def main(argv=None):
    parser = argparse.ArgumentParser(description="predicted.gg 预测市场稳健策略机器人（默认 dry-run）")
    parser.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"),
                        help="配置文件路径（不存在则用内置默认值）")
    parser.add_argument("--key-file", default="", help="API key 文件（须 600 权限）")
    parser.add_argument("--live", action="store_true",
                        help="实盘下单（模拟资金）。须同时把配置 dry_run 设为 false，双重确认")
    parser.add_argument("--rounds", type=int, default=1, help="连续跑几轮（默认 1）")
    parser.add_argument("--interval", type=int, default=3600, help="轮间隔秒数（默认 3600）")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    logger = Logger()
    api_key = load_api_key(cfg, args.key_file, logger)
    logger = Logger(secrets=[api_key])

    dry_run = bool(cfg["dry_run"]) or not args.live
    if args.live and cfg["dry_run"]:
        logger.warn("已传 --live 但配置 dry_run=true，仍按 dry-run 运行（双重确认未满足）")
    if not dry_run and not api_key:
        logger.error("实盘模式无 API key，拒绝启动")
        return 2
    if not dry_run and cfg["commit8"] == "00000000":
        logger.error("实盘模式 commit8 仍是占位值 00000000，拒绝启动（标签须对应真实提交）")
        return 2

    state_path = cfg["state_file"]
    if not os.path.isabs(state_path):
        state_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), state_path)
    client = PredictedClient(cfg["base_url"], api_key, dry_run, logger,
                             timeout=cfg["request_timeout_seconds"])
    bot = SteadyBot(cfg, client, State(state_path), logger)
    for i in range(args.rounds):
        if i:
            time.sleep(args.interval)
        result = bot.run_once()
        logger.info(f"第 {i + 1} 轮结果：{result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
