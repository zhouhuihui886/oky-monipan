"""均线排列策略（用户自定义）：MA5/10/20/60/120 + 放量突破。

## 开多条件（全部满足）
1. 五线多头排列：MA5 > MA10 > MA20 > MA60 > MA120
2. 均线向上发散：MA5 与 MA10 的间距 > 上一根的间距
3. 出现中大阳线：实体涨幅 >= ma_big_body_pct
4. 量能爆发：当根成交量 >= 前 ma_vol_lookback 根均量 × ma_vol_mult

## 开空条件：完全对称

## 持仓管理（多头）
- 硬止损：跌破 MA120 × (1 - ma_stop_below) 全平
- 趋势离场：跌破 MA20 全平（"跌回MA20下方"）
- 横盘管理：持仓 >= ma_flat_bars 根K线且价格偏离入场价 <= ma_flat_tolerance
  -> 减仓50%（订单打 MACUT 标记）+ 剩余仓位保本损（止损上移到入场价）
  -> 张数不足减半时，直接上移保本损不减仓
空头完全对称。

## 仓位管理（用户规则）
- 逐仓 + 高杠杆，单笔止损金额 = 名义 × 止损距离
- 仓位大小按止损空间倒推：notional = 风险预算 / 止损距离
- 全局预算：所有仓位止损总额 <= equity × ma_global_risk_pct
  （其他持仓占用按名义 × ma_est_risk_per_pos 保守估算）

## 无状态说明（云端每轮全新容器）
所有状态从交易所数据重建：入场价/入场时间来自持仓接口，
横盘减仓历史来自 MACUT 标记订单，不依赖内存。
"""
import logging
import math

from strategies.base import Signal, Strategy
from strategies.indicators import sma

logger = logging.getLogger(__name__)

# K线周期 -> 毫秒（横盘持仓时长换算用）
TF_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000,
    "4h": 14_400_000, "1d": 86_400_000,
}


class MaRankStrategy(Strategy):
    name = "ma"

    def compute_signal(self, symbol: str, ohlcv: list, position: dict, equity: float) -> Signal:
        # 开仓信号用已收盘K线（最后一根是未收盘的，会反复变化）
        closed = ohlcv[:-1] if len(ohlcv) > 1 else ohlcv
        if len(closed) < 125:
            return Signal(symbol, "hold", 0, f"K线不足({len(closed)}<125)，等待")

        closes = [float(b[4]) for b in closed]
        vols = [float(b[5]) for b in closed]
        price = float(ohlcv[-1][4])  # 实时价用于持仓管理

        ma5 = sma(closes, 5)
        ma10 = sma(closes, 10)
        ma20 = sma(closes, 20)
        ma60 = sma(closes, 60)
        ma120 = sma(closes, 120)
        if ma120[-1] == 0:
            return Signal(symbol, "hold", 0, "均线数据不足")

        # ---------- 持仓管理优先 ----------
        if position["side"] == "long":
            return self._manage(symbol, position, "long", price, ma20[-1], ma120[-1])
        if position["side"] == "short":
            return self._manage(symbol, position, "short", price, ma20[-1], ma120[-1])

        # ---------- 开仓信号（用最后一根已收盘K线） ----------
        bull = (ma5[-1] > ma10[-1] > ma20[-1] > ma60[-1] > ma120[-1])
        bear = (ma5[-1] < ma10[-1] < ma20[-1] < ma60[-1] < ma120[-1])
        # 发散：MA5 与 MA10 间距在扩大（相邻均线正在拉开）
        spread_now = ma5[-1] - ma10[-1]
        spread_prev = ma5[-2] - ma10[-2]
        diverge_up = spread_now > spread_prev > 0
        diverge_down = spread_now < spread_prev < 0

        last_o, last_c = float(closed[-1][1]), float(closed[-1][4])
        body_pct = (last_c - last_o) / last_o if last_o > 0 else 0
        big_bull = body_pct >= self.config.ma_big_body_pct
        big_bear = -body_pct >= self.config.ma_big_body_pct

        lookback = self.config.ma_vol_lookback
        avg_vol = (sum(vols[-1 - lookback:-1]) / lookback) if len(vols) > lookback else 0
        vol_burst = avg_vol > 0 and vols[-1] >= self.config.ma_vol_mult * avg_vol

        base_reason = (
            f"MA5={ma5[-1]:.2f} MA10={ma10[-1]:.2f} MA20={ma20[-1]:.2f} "
            f"MA60={ma60[-1]:.2f} MA120={ma120[-1]:.2f} "
            f"实体={body_pct*100:.2f}% 量比={vols[-1]/avg_vol:.1f}x" if avg_vol > 0 else "均量=0"
        )

        if bull and diverge_up and big_bull and vol_burst:
            return self._entry_signal(symbol, "long", equity, ma120[-1], base_reason)
        if bear and diverge_down and big_bear and vol_burst:
            return self._entry_signal(symbol, "short", equity, ma120[-1], base_reason)

        why = []
        if bull:
            why.append("多头排列" + ("" if diverge_up else "(未发散)"))
        if bear:
            why.append("空头排列" + ("" if diverge_down else "(未发散)"))
        if not why:
            why.append("无排列")
        return Signal(symbol, "hold", 0, f"{'+'.join(why)} | {base_reason}")

    # ---------- 开仓：按止损空间倒推仓位 ----------

    def _entry_signal(self, symbol: str, side: str, equity: float,
                      ma120: float, base_reason: str) -> Signal:
        stop_below = self.config.ma_stop_below
        if side == "long":
            stop = ma120 * (1 - stop_below)
        else:
            stop = ma120 * (1 + stop_below)

        price_now = self.exchange.get_ticker_price(symbol)
        if price_now <= 0:
            return Signal(symbol, "hold", 0, "无法获取现价")

        dist = abs(price_now - stop) / price_now
        if dist <= 0.001:
            return Signal(symbol, "hold", 0, "止损空间过小，放弃")

        budget = self._risk_budget(equity, exclude=symbol)
        if budget <= 0:
            return Signal(symbol, "hold", 0, "全局风险预算已用尽，不开新仓")

        notional = budget / dist
        # 名义上限：保证金约束 与 全局风控(allow_order)的粗筛口径 保持一致，
        # 避免止损距离小时被风控误拦。真实风险仍由预算锁死在 <= 10%权益。
        max_notional = min(
            equity * self.config.leverage * 0.9,
            self.config.max_single_loss_pct * equity * self.config.leverage,
        )
        if notional > max_notional:
            notional = max_notional

        market = self.exchange.ex.market(symbol)
        contract_size = float(market.get("contractSize") or 1)
        contracts = int(notional / (price_now * contract_size))
        if contracts < 1:
            return Signal(symbol, "hold", 0,
                          f"预算不足最小张数(需名义≈{price_now*contract_size:.0f}，"
                          f"预算折算≈{notional:.0f})")

        amount = contracts * contract_size
        actual_risk = amount * price_now * dist
        reason = (f"{side}开仓: 排列+发散+{'阳' if side=='long' else '阴'}线放量 | "
                  f"止损={stop:.2f} 距离={dist*100:.1f}% 仓位={contracts}张 "
                  f"止损金额≈{actual_risk:.0f}U")
        logger.info(f"[{symbol}] {reason}")
        return Signal(symbol, side, amount, reason)

    def _risk_budget(self, equity: float, exclude: str) -> float:
        """全局风险预算 = equity×pct - 其他持仓的止损金额(保守估计)。"""
        total = equity * self.config.ma_global_risk_pct
        occupied = 0.0
        try:
            for pos in self.exchange.get_all_positions():
                if pos.get("symbol") == exclude:
                    continue
                entry = float(pos.get("entry") or 0)
                occupied += abs(pos.get("amount", 0)) * entry * self.config.ma_est_risk_per_pos
        except Exception as e:
            logger.warning(f"计算已占用风险预算失败（按0处理）: {e}")
        return total - occupied

    # ---------- 持仓管理 ----------

    def _manage(self, symbol: str, position: dict, side: str,
                price: float, ma20: float, ma120: float) -> Signal:
        entry = float(position.get("entry") or 0)
        since = int(position.get("since") or 0)
        amount = float(position.get("amount") or 0)
        stop_below = self.config.ma_stop_below

        cut_done = self.exchange.has_cut_tag(symbol, since)
        if side == "long":
            hard_stop = entry if cut_done else ma120 * (1 - stop_below)
            if entry > 0 and price <= hard_stop:
                return Signal(symbol, "flat", 0,
                              f"多仓止损: {price:.2f} <= {hard_stop:.2f}"
                              f"({'保本' if cut_done else 'MA120下方'})")
            if price < ma20:
                return Signal(symbol, "flat", 0,
                              f"多仓离场: 跌回MA20({ma20:.2f})下方")
        else:
            hard_stop = entry if cut_done else ma120 * (1 + stop_below)
            if entry > 0 and price >= hard_stop:
                return Signal(symbol, "flat", 0,
                              f"空仓止损: {price:.2f} >= {hard_stop:.2f}"
                              f"({'保本' if cut_done else 'MA120上方'})")
            if price > ma20:
                return Signal(symbol, "flat", 0,
                              f"空仓离场: 涨回MA20({ma20:.2f})上方")

        # 横盘管理：持仓 >= N 根K线 且 价格贴着入场价
        tf_ms = TF_MS.get(self.config.timeframe, 900_000)
        bars_held = (self._now_ms() - since) / tf_ms if since > 0 else 0
        flat_ok = (entry > 0 and bars_held >= self.config.ma_flat_bars
                   and abs(price / entry - 1) <= self.config.ma_flat_tolerance)
        if flat_ok and not cut_done:
            market = self.exchange.ex.market(symbol)
            contract_size = float(market.get("contractSize") or 1)
            half = math.floor(amount / 2 / contract_size) * contract_size
            if half >= contract_size:
                logger.info(f"[{symbol}] 横盘{bars_held:.0f}根K线，减仓一半: "
                            f"{amount:.4f} -> {half:.4f}，剩余保本损")
                return Signal(symbol, side, half,
                              f"横盘减仓50%({bars_held:.0f}根, 偏离"
                              f"{(price/entry-1)*100:.2f}%)，剩余保本损",
                              tag="MACUT")
            # 张数不足以减半：直接保本损
            logger.info(f"[{symbol}] 横盘但张数不足减半，止损上移到保本价 {entry:.2f}")
            return Signal(symbol, side, amount, "横盘保本损(张数不足减半)")
        if cut_done and flat_ok:
            return Signal(symbol, side, amount, "已减仓+保本损，横盘持有")

        note = "保本损" if cut_done else f"硬止损MA120{'下方' if side=='long' else '上方'}2.5%"
        return Signal(symbol, "hold", 0, f"持仓{side}持有({note}) | 持仓{bars_held:.0f}根")

    @staticmethod
    def _now_ms() -> int:
        import time
        return int(time.time() * 1000)
