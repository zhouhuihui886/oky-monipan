"""OKX 模拟盘交易所封装：基于 ccxt，统一处理模拟盘开关、下单、持仓与精度。"""
import logging
import math
import time
from typing import Optional, Dict, List

import ccxt

from config import Config

logger = logging.getLogger(__name__)


class OkxExchange:
    """OKX 永续合约模拟盘交易封装。

    安全要点：
    - 实例化后第一件事就是 set_sandbox_mode(True)，请求头带 x-simulated-trading: 1
    - 本类没有任何切换到实盘的接口（config.simulated 恒为 True）
    """

    def __init__(self, config: Config):
        self.config = config
        self.ex = ccxt.okx({
            "apiKey": config.api_key,
            "secret": config.api_secret,
            "password": config.api_passphrase,
            "enableRateLimit": True,
            "timeout": 20000,
            "options": {"defaultType": "swap"},
        })
        # 关键：必须在任何其他调用之前启用模拟盘
        self.ex.set_sandbox_mode(True)
        self.ex.load_markets()
        self._leverage_set: set = set()
        # 自动检测账户持仓模式（单向 net / 双向 long_short_mode），
        # 不再依赖 .env 手填——填错会导致下单报 posSide error。
        self.is_hedge = self._detect_hedge_mode()
        logger.info("OKX 模拟盘初始化完成（x-simulated-trading: 1）")

    def _detect_hedge_mode(self) -> bool:
        """读取账户真实持仓模式，双向返回 True。检测失败时回退到配置文件。"""
        try:
            cfg = self.ex.privateGetAccountConfig()["data"][0]
            pos_mode = cfg.get("posMode")
            is_hedge = pos_mode == "long_short_mode"
            logger.info(f"账户持仓模式自动检测: {pos_mode} -> {'双向' if is_hedge else '单向'}")
            return is_hedge
        except Exception as e:
            logger.warning(f"持仓模式自动检测失败，回退配置值: {e}")
            return self.config.pos_mode == "hedge"

    # ---------- 只读查询 ----------

    def fetch_ohlcv(self, symbol: str, timeframe: str, limit: int) -> List[list]:
        bars = self.ex.fetch_ohlcv(symbol, timeframe, limit=limit)
        if not bars or len(bars) < 2:
            raise RuntimeError(f"{symbol} 获取 K 线失败或数据不足")
        return bars

    def get_ticker_price(self, symbol: str) -> float:
        ticker = self.ex.fetch_ticker(symbol)
        price = ticker.get("last") or ticker.get("close")
        if not price:
            raise RuntimeError(f"{symbol} 无法获取最新价")
        return float(price)

    def get_funding_rate(self, symbol: str):
        """当前资金费率（小数，如 0.0001 = 0.01%）。

        OKX 永续合约资金费率：正数=多头付空头，负数=空头付多头。
        取不到时返回 None（调用方据此跳过费率过滤，避免接口抖动误伤开仓）。
        """
        try:
            fr = self.ex.fetch_funding_rate(symbol)
            rate = fr.get("fundingRate")
            if rate is None:
                return None
            return float(rate)
        except Exception as e:
            logger.warning(f"{symbol} 获取资金费率失败（本次跳过费率过滤）: {e}")
            return None

    def get_equity(self) -> float:
        """账户 USDT 权益。"""
        balance = self.ex.fetch_balance()
        usdt = balance.get("USDT", {})
        total = usdt.get("total") or balance.get("total", {}).get("USDT") or 0
        return float(total)

    def get_position(self, symbol: str) -> Dict:
        """返回统一持仓结构：
        {'side': long/short/flat, 'amount': 基础币数量, 'entry': 开仓均价, 'since': 开仓时间ms}
        """
        positions = self.ex.fetch_positions([symbol])
        for p in positions:
            if p.get("symbol") != symbol:
                continue
            amount = abs(float(p.get("amount") or 0))
            if amount <= 0:
                # 兼容合约张数字段
                contracts = abs(float(p.get("contracts") or 0))
                contract_size = float((self.ex.market(symbol).get("contractSize") or 1))
                amount = contracts * contract_size
            if amount > 1e-9:
                entry = float(p.get("entryPrice") or 0)
                since = int(p.get("timestamp") or 0)
                return {"side": p.get("side", "long"), "amount": amount,
                        "entry": entry, "since": since}
        return {"side": "flat", "amount": 0.0, "entry": 0.0, "since": 0}

    def get_all_positions(self) -> List[Dict]:
        result = []
        for symbol in self.config.symbols:
            pos = self.get_position(symbol)
            if pos["side"] != "flat":
                result.append({"symbol": symbol, **pos})
        return result

    # 减仓/加仓标记（v2.3：减半可无限次重复，故按 tag 计数而非布尔）
    CUT_TAG = "MACUT"      # 兼容旧版
    CUT_TAG1 = "MACUT1"    # 新横盘N根减半
    CUT_TAG2 = "MACUT2"    # 旧版：破5/10/20三线减半（保留兼容）
    CUT_TAG20 = "MACUT20"  # 新版：实体跌破/涨破 MA20 减半
    CUT_TAG60 = "MACUT60"  # v3.3：触碰 MA60 减半仓（最新K线最高/最低价触碰即减，不等收盘，止盈止损都适用）
    CUT_TAG_BIGK = "MACUTBIG"  # v2.9：大K线后反转减半仓（大阳后阴/星、大阴后阳/星）
    CUT_TAG_WICK = "MACUTWICK"  # v3.7：15m收盘长影线减半仓（做多长上影/做空长下影）

    # 加仓标记
    CUT_TAG_ADD = "MAADD"  # 趋势中继加仓（浮盈+整理后站上/跌破五线的带量中大K线）

    def _tagged_orders_since(self, symbol: str, since_ms: int = 0) -> list:
        """返回该品种自 since_ms 之后所有带 MACUT*/MAADD 标记的已成交订单，
        每项为 (timestamp_ms, tag)。查询失败返回空列表。"""
        out = []
        try:
            orders = self.ex.fetch_closed_orders(symbol, limit=100)
            for o in orders:
                info = o.get("info") or {}
                t = o.get("tag") or info.get("tag")
                if not t or not (str(t).startswith("MACUT") or str(t) == self.CUT_TAG_ADD):
                    continue
                ts = int(o.get("timestamp") or 0)
                if ts >= since_ms:
                    out.append((ts, str(t)))
        except Exception as e:
            logger.warning(f"{symbol} 查询标记订单失败（按未执行处理）: {e}")
        return out

    def count_cut_tags(self, symbol: str, since_ms: int = 0, tag: str = None) -> int:
        """本次持仓周期内指定 tag 的减仓次数（tag=None 统计所有 MACUT*）。
        用于判断"是否已减过 N 次"。查询失败返回 0（保守：允许继续减）。"""
        orders = self._tagged_orders_since(symbol, since_ms)
        if tag is None:
            return sum(1 for _, t in orders if t.startswith("MACUT"))
        return sum(1 for _, t in orders if t == tag)

    def last_action_ts(self, symbol: str, since_ms: int = 0) -> int:
        """本次持仓周期内最后一次减仓/加仓的时间戳（ms），无则回退到 since_ms。
        用于判断"距上次动作已走够多少根K线"（横盘重新起算/加仓冷却）。"""
        orders = self._tagged_orders_since(symbol, since_ms)
        return max((ts for ts, _ in orders), default=since_ms)

    def has_cut_tag(self, symbol: str, since_ms: int = 0, tag: str = None) -> bool:
        """兼容旧接口：本次持仓周期内是否存在指定减仓标记（等价于次数>0）。"""
        if tag is None:
            return self.count_cut_tags(symbol, since_ms) > 0
        return self.count_cut_tags(symbol, since_ms, tag) > 0

    # ---------- 交易操作 ----------

    def ensure_leverage(self, symbol: str, pos_side: Optional[str] = None):
        """为品种设置杠杆（每个品种每方向只设一次）。
        逐仓模式需要指定 mgnMode；双向持仓下逐仓还需 posSide。
        """
        key = (symbol, pos_side or "net")
        if key in self._leverage_set:
            return
        base_params = {}
        if self.config.margin_mode == "isolated":
            base_params["mgnMode"] = "isolated"
        if self.is_hedge and pos_side:
            base_params["posSide"] = pos_side
        try:
            self.ex.set_leverage(self.config.leverage, symbol, base_params)
            self._leverage_set.add(key)
            logger.info(f"{symbol} 杠杆设置为 {self.config.leverage}x ({self.config.margin_mode})")
        except ccxt.BaseError as e:
            # 部分账户不允许 API 改杠杆，已在网页端设置时忽略
            logger.warning(f"{symbol} 设置杠杆失败（可能已在网页端设置）: {e}")
            self._leverage_set.add(key)

    def _precision_amount(self, symbol: str, amount: float) -> float:
        """按合约张数向上取整到合法最小单位。

        ccxt 的 amount_to_precision 对低于最小精度的数量会直接抛 InvalidOrder，
        因此这里先按 contractSize 向上取整，避免小额订单下单失败或静默跳过。
        同时限制放大倍数，防止名义价值被放大到远超配置值。
        """
        if amount <= 0:
            return 0.0
        market = self.ex.market(symbol)
        limits = (market.get("limits", {}).get("amount", {}) or {})
        min_amount = float(limits.get("min") or 0)
        step = float(market.get("contractSize") or min_amount or 0)

        if step > 0:
            contracts = math.ceil(amount / step - 1e-9)
            new_amount = contracts * step
            if new_amount < min_amount:
                new_amount = min_amount
            if amount > 0 and new_amount / amount > 3:
                logger.warning(
                    f"{symbol} 目标数量 {amount:.6f} 需放大 {new_amount/amount:.1f} 倍才达最小张数，"
                    f"超过3倍上限，跳过下单"
                )
                return 0.0
            if new_amount > amount * 1.01:
                logger.info(f"{symbol} 数量按合约张数向上取整: {amount:.6f} -> {new_amount:.6f}")
            amount = new_amount
        return float(self.ex.amount_to_precision(symbol, amount))

    def _build_params(self, pos_side: Optional[str], tag: Optional[str] = None) -> dict:
        """双向持仓模式需要 posSide；逐仓模式需要 tdMode；tag 用于订单标记。"""
        params = {}
        if self.is_hedge and pos_side:
            params["posSide"] = pos_side
        if self.config.margin_mode == "isolated":
            params["tdMode"] = "isolated"
        if tag:
            params["tag"] = tag
        return params

    def _create_market_order(self, symbol: str, side: str, amount: float,
                             pos_side: Optional[str] = None, is_close: bool = False,
                             tag: Optional[str] = None) -> Optional[dict]:
        """amount 为基础币数量（如 ETH 个数）。ccxt okx 的 create_order amount
        单位是合约张数（sz），必须先做 基础币 -> 张数 换算，否则名义价值会
        按 contractSize 缩小（曾导致 0.3 ETH 变 0.03 ETH 的 10 倍缩量）。

        is_close=True（平仓/减仓）：按张数原样下单，不做向上取整和放大保护，
        否则小于一张的残留仓位会因凑整放大被拦而永远平不掉。
        """
        market = self.ex.market(symbol)
        contract_size = float(market.get("contractSize") or 1)
        if is_close:
            if amount <= 0:
                return None
            contracts = amount / contract_size if contract_size > 0 else amount
        else:
            amount = self._precision_amount(symbol, amount)
            if amount <= 0:
                logger.warning(f"{symbol} 下单数量过小，跳过（amount={amount}）")
                return None
            contracts = amount / contract_size if contract_size > 0 else amount
        params = self._build_params(pos_side, tag)
        order = self.ex.create_order(symbol, "market", side, contracts, None, params)
        logger.info(f"[模拟盘下单] {symbol} {side} {amount:.6f}({contracts}张) @市价 | "
                    f"posSide={pos_side or 'net'} tdMode={self.config.margin_mode} tag={tag or '-'}")
        return order

    def open_long(self, symbol: str, amount: float, tag: Optional[str] = None) -> Optional[dict]:
        self.ensure_leverage(symbol, "long")
        return self._create_market_order(symbol, "buy", amount, "long", tag=tag)

    def open_short(self, symbol: str, amount: float, tag: Optional[str] = None) -> Optional[dict]:
        self.ensure_leverage(symbol, "short")
        return self._create_market_order(symbol, "sell", amount, "short", tag=tag)

    def close_long(self, symbol: str, amount: float, tag: Optional[str] = None) -> Optional[dict]:
        return self._create_market_order(symbol, "sell", amount, "long", is_close=True, tag=tag)

    def close_short(self, symbol: str, amount: float, tag: Optional[str] = None) -> Optional[dict]:
        return self._create_market_order(symbol, "buy", amount, "short", is_close=True, tag=tag)

    def close_all(self, symbol: str):
        """紧急平仓：按当前持仓方向全平。"""
        pos = self.get_position(symbol)
        if pos["side"] == "long":
            return self.close_long(symbol, pos["amount"])
        elif pos["side"] == "short":
            return self.close_short(symbol, pos["amount"])
        return None
