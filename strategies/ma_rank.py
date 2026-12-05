"""均线排列策略（用户自定义 v2.2）：MA5/10/20/60/120 + 放量突破 + 3条独立止盈。

## 开仓条件（全部满足）
1. 大周期立场（v2 新逻辑，不再要求五线依次排列）：
   - 做多：MA120 最低、MA60 次低，MA5/10/20 三条【集体】位于 MA60 之上
         即 ma120 < ma60 < min(ma5, ma10, ma20)
   - 做空：MA120 最高、MA60 次高，MA5/10/20 三条【集体】位于 MA60 之下
         即 ma120 > ma60 > max(ma5, ma10, ma20)
   - 三条小周期均线内部顺序不重要，只要集体在大均线一侧
2. 发散：短线集体与 MA60 的间距在扩大（趋势强化）
3. 实体：15分钟 K 线实体涨跌幅 >= ma_big_body_pct
4. 量能：当根成交量 >= 前 ma_vol_lookback 根均量 × ma_vol_mult
5. 实体收盘位置（v2.1 新增）：15分钟 K 线实体【收盘价】
   - 做多：必须收在全部五条均线之上（last_close > max(五线)）
   - 做空：必须收在全部五条均线之下（last_close < min(五线)）
6. 所有信号均基于【已收盘】K 线，收盘确认后才生效

## 持仓管理（3条独立止盈，v2.2）
三条止盈彼此独立，各自只用自己的标记位判断是否已执行，互不依赖：
- 止盈1（横盘减半）：横盘 >= ma_flat_bars(10) 根K线且贴近入场价 -> 减半（tag=MACUT1）
- 止盈2（破三线减半）：15分钟【实体(收盘价)】反向跌破/涨破 MA5/10/20 三线
                      -> 减半（tag=MACUT2），不再要求先执行止盈1；两级可各自独立触发
- 止盈3（破MA120全平）：15分钟【实体】反向突破 MA120 -> 全部平仓（最高优先级，无条件）
- 三级可先后各自触发：例如先破三线减半，后续横盘再减半，最后破MA120全部平仓
- 取消保本损：不再把止损上移到入场价，离场完全交给上面三条规则

## 仓位管理（用户规则）
- 逐仓 + 高杠杆，单笔止损金额 = 名义 × 止损距离
- 仓位按止损空间倒推：notional = 风险预算 / 止损距离
- 全局风险预算 equity × ma_global_risk_pct，按币种权重 4:3:3 分配
  （BTC 40% / ETH 30% / SOL 30%）

## 无状态说明（云端每轮全新容器）
所有状态从交易所数据重建：入场价/入场时间来自持仓接口，
两级减仓历史来自 MACUT1/MACUT2 标记订单，不依赖内存。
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
        # 开仓/止盈信号用已收盘K线（最后一根未收盘会反复变化）
        closed = ohlcv[:-1] if len(ohlcv) > 1 else ohlcv
        if len(closed) < 125:
            return Signal(symbol, "hold", 0, f"K线不足({len(closed)}<125)，等待")

        closes = [float(b[4]) for b in closed]
        vols = [float(b[5]) for b in closed]
        price = float(ohlcv[-1][4])            # 实时价：横盘偏离度用
        last_close = float(closed[-1][4])      # 实体收盘价：突破/止盈判断用

        ma5 = sma(closes, 5)
        ma10 = sma(closes, 10)
        ma20 = sma(closes, 20)
        ma60 = sma(closes, 60)
        ma120 = sma(closes, 120)
        if ma120[-1] == 0:
            return Signal(symbol, "hold", 0, "均线数据不足")

        # ---------- 持仓管理优先（三级止盈） ----------
        if position["side"] == "long":
            return self._manage(symbol, position, "long", price, last_close,
                                ma5[-1], ma10[-1], ma20[-1], ma60[-1], ma120[-1])
        if position["side"] == "short":
            return self._manage(symbol, position, "short", price, last_close,
                                ma5[-1], ma10[-1], ma20[-1], ma60[-1], ma120[-1])

        # ---------- 开仓信号（v2 排列逻辑） ----------
        m5, m10, m20, m60, m120 = ma5[-1], ma10[-1], ma20[-1], ma60[-1], ma120[-1]
        # 做多：120 最低、60 次低，5/10/20 集体在 60 之上
        bull = (m120 < m60) and (m60 < min(m5, m10, m20))
        # 做空：120 最高、60 次高，5/10/20 集体在 60 之下
        bear = (m120 > m60) and (m60 > max(m5, m10, m20))

        # 发散：短线集体与 MA60 的间距在扩大（不再依赖 5/10 内部顺序）
        gap_now = min(m5, m10, m20) - m60
        gap_prev = min(ma5[-2], ma10[-2], ma20[-2]) - ma60[-2]
        diverge_up = gap_now > gap_prev > 0

        gap_now_d = m60 - max(m5, m10, m20)
        gap_prev_d = ma60[-2] - max(ma5[-2], ma10[-2], ma20[-2])
        diverge_down = gap_now_d > gap_prev_d > 0

        # 实体（用已收盘K线）
        last_o = float(closed[-1][1])
        body_pct = (last_close - last_o) / last_o if last_o > 0 else 0
        big_bull = body_pct >= self.config.ma_big_body_pct
        big_bear = -body_pct >= self.config.ma_big_body_pct

        lookback = self.config.ma_vol_lookback
        avg_vol = (sum(vols[-1 - lookback:-1]) / lookback) if len(vols) > lookback else 0
        vol_burst = avg_vol > 0 and vols[-1] >= self.config.ma_vol_mult * avg_vol

        # 实体收盘位置（v2.1）：做多收盘须站上全部五线，做空收盘须跌破全部五线
        five_max = max(m5, m10, m20, m60, m120)
        five_min = min(m5, m10, m20, m60, m120)
        close_above_five = last_close > five_max
        close_below_five = last_close < five_min

        base_reason = (
            f"MA5={m5:.2f} MA10={m10:.2f} MA20={m20:.2f} MA60={m60:.2f} MA120={m120:.2f} "
            f"实体={body_pct*100:.2f}% 量比={vols[-1]/avg_vol:.1f}x "
            f"收盘={'站上五线' if close_above_five else ('跌破五线' if close_below_five else '五线内')}"
            if avg_vol > 0 else "均量=0"
        )

        if bull and diverge_up and big_bull and vol_burst and close_above_five:
            return self._entry_signal(symbol, "long", equity, m120, base_reason)
        if bear and diverge_down and big_bear and vol_burst and close_below_five:
            return self._entry_signal(symbol, "short", equity, m120, base_reason)

        why = []
        if bull:
            why.append("三线集体在60上方" + ("" if diverge_up else "(未发散)"))
            if not close_above_five:
                why.append("收盘未站上五线")
        elif bear:
            why.append("三线集体在60下方" + ("" if diverge_down else "(未发散)"))
            if not close_below_five:
                why.append("收盘未跌破五线")
        else:
            why.append("无大周期排列")
        return Signal(symbol, "hold", 0, f"{'+'.join(why)} | {base_reason}")

    # ---------- 开仓：按止损空间倒推仓位 ----------

    def _entry_signal(self, symbol: str, side: str, equity: float,
                      ma120: float, base_reason: str) -> Signal:
        # 止损线 = MA120 本身（实体突破即全平）；最小距离用 ma_stop_below 兜底
        stop = ma120
        price_now = self.exchange.get_ticker_price(symbol)
        if price_now <= 0:
            return Signal(symbol, "hold", 0, "无法获取现价")

        dist = abs(price_now - stop) / price_now
        dist = max(dist, self.config.ma_stop_below)  # 防止贴着 MA120 时仓位爆炸
        if dist <= 0.001:
            return Signal(symbol, "hold", 0, "止损空间过小，放弃")

        budget = self._risk_budget(equity, symbol)
        if budget <= 0:
            return Signal(symbol, "hold", 0, "该品种风险预算已用尽，不开新仓")

        notional = budget / dist
        # 名义上限：保证金约束 与 全局风控粗筛口径一致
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
        reason = (f"{side}开仓: 大周期排列+发散+{'阳' if side=='long' else '阴'}线放量 | "
                  f"全平线MA120={stop:.2f} 距离={dist*100:.1f}% 仓位={contracts}张 "
                  f"止损金额≈{actual_risk:.0f}U")
        logger.info(f"[{symbol}] {reason}")
        return Signal(symbol, side, amount, reason)

    def _risk_budget(self, equity: float, symbol: str) -> float:
        """按币种权重分配全局风险预算（如 BTC:ETH:SOL=4:3:3）。"""
        weights = self.config.ma_symbol_weights or {}
        total_w = sum(weights.get(s, 1.0) for s in self.config.symbols) or 1.0
        w = weights.get(symbol, 1.0)
        share = equity * self.config.ma_global_risk_pct * (w / total_w)
        # 扣除本品种已占用风险（同品种若已有仓位）
        occupied = 0.0
        try:
            for pos in self.exchange.get_all_positions():
                if pos.get("symbol") == symbol:
                    entry = float(pos.get("entry") or 0)
                    occupied += abs(pos.get("amount", 0)) * entry * self.config.ma_est_risk_per_pos
        except Exception as e:
            logger.warning(f"计算已占用风险预算失败（按0处理）: {e}")
        return share - occupied

    # ---------- 持仓管理：三级止盈 ----------

    def _manage(self, symbol: str, position: dict, side: str,
                price: float, last_close: float,
                ma5: float, ma10: float, ma20: float, ma60: float, ma120: float) -> Signal:
        entry = float(position.get("entry") or 0)
        since = int(position.get("since") or 0)
        amount = float(position.get("amount") or 0)

        cut1 = self.exchange.has_cut_tag(symbol, since, self.exchange.CUT_TAG1)
        cut2 = self.exchange.has_cut_tag(symbol, since, self.exchange.CUT_TAG2)

        # ===== 止盈3（最高优先级）：实体反向突破 MA120 -> 全平 =====
        # 无条件独立：破 MA120 即全平，不看前两级是否已执行
        if side == "long" and last_close < ma120:
            return Signal(symbol, "flat", 0,
                          f"多仓全平: 实体跌破MA120({last_close:.2f}<{ma120:.2f})")
        if side == "short" and last_close > ma120:
            return Signal(symbol, "flat", 0,
                          f"空仓全平: 实体涨破MA120({last_close:.2f}>{ma120:.2f})")

        # ===== 止盈2（独立）：实体反向跌破/涨破 5/10/20 三线 -> 减半 =====
        # v2.2：不再要求 cut1 先执行；只靠自身 MACUT2 标记防止同一持仓周期重复减仓
        if not cut2:
            if side == "long" and last_close < min(ma5, ma10, ma20):
                sig = self._cut(symbol, side, amount, self.config.ma_cut2_ratio,
                                self.exchange.CUT_TAG2, "实体跌破5/10/20三线")
                if sig:
                    return sig
            if side == "short" and last_close > max(ma5, ma10, ma20):
                sig = self._cut(symbol, side, amount, self.config.ma_cut2_ratio,
                                self.exchange.CUT_TAG2, "实体涨破5/10/20三线")
                if sig:
                    return sig

        # ===== 止盈1（独立）：横盘 N 根 -> 减半 =====
        # v2.2：不再被止盈2屏蔽；只靠自身 MACUT1 标记防止同一持仓周期重复减仓
        if not cut1:
            tf_ms = TF_MS.get(self.config.timeframe, 900_000)
            bars_held = (self._now_ms() - since) / tf_ms if since > 0 else 0
            flat_ok = (entry > 0 and bars_held >= self.config.ma_flat_bars
                       and abs(price / entry - 1) <= self.config.ma_flat_tolerance)
            if flat_ok:
                sig = self._cut(symbol, side, amount, self.config.ma_cut1_ratio,
                                self.exchange.CUT_TAG1,
                                f"横盘{bars_held:.0f}根, 偏离{(price/entry-1)*100:.2f}%")
                if sig:
                    return sig

        note = f"止盈1{'已' if cut1 else '未'}减/止盈2{'已' if cut2 else '未'}减/等破MA120"
        return Signal(symbol, "hold", 0, f"持仓{side}持有({note})")

    def _cut(self, symbol, side, amount, ratio, tag, reason):
        """生成减仓信号：目标仓位 = 当前 × (1 - ratio)；张数不足则跳过。"""
        try:
            market = self.exchange.ex.market(symbol)
            contract_size = float(market.get("contractSize") or 1)
        except Exception:
            contract_size = 1.0
        target = amount * (1 - ratio)
        if target < contract_size:  # 减完不足最小张数，跳过
            logger.info(f"[{symbol}] {reason}，但减仓后不足最小张数，跳过")
            return None
        logger.info(f"[{symbol}] {reason}，减仓 {amount:.4f} -> {target:.4f} (tag={tag})")
        return Signal(symbol, side, target, f"{reason} 减仓{tag}", tag=tag)

    @staticmethod
    def _now_ms() -> int:
        import time
        return int(time.time() * 1000)
