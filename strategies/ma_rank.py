"""均线排列策略（用户自定义 v2.4）：MA5/10/20/60/120 + 放量突破 + 动态止盈/中继加仓。

## 开仓条件（全部满足，仅用于新开仓）
1. 大周期立场（v2 新逻辑，不再要求五线依次排列）：
   - 做多：MA120 最低、MA60 次低，MA5/10/20 三条【集体】位于 MA60 之上
         即 ma120 < ma60 < min(ma5, ma10, ma20)
   - 做空：MA120 最高、MA60 次高，MA5/10/20 三条【集体】位于 MA60 之下
         即 ma120 > ma60 > max(ma5, ma10, ma20)
   - 三条小周期均线内部顺序不重要，只要集体在大均线一侧
2. 发散：短线集体与 MA60 的间距在扩大（趋势强化）
3. 实体（v3.6 动态门槛）：15分钟 K 线实体涨跌幅绝对值 >= 最近 ma_body_avg_lookback(10) 根已收盘K线
   实体涨跌幅绝对值的均值 × ma_body_avg_mult(2)；取代原固定 ma_big_body_pct/ma_add_body_pct 门槛，
   开仓与加仓统一使用此动态门槛。基准窗口不含当前信号K线本身，避免信号K线自我抬高均值。
4. 量能：当根成交量 >= 前 ma_vol_lookback 根均量 × ma_vol_mult
5. 实体收盘位置（v2.1 新增）：15分钟 K 线实体【收盘价】
   - 做多：必须收在全部五条均线之上（last_close > max(五线)）
   - 做空：必须收在全部五条均线之下（last_close < min(五线)）
6. 影线（方向相关，仅开仓）：顺势影线不限、逆势影线受限
   - 做多：下影线是顺势信号（越长越好，不限）；上影线是逆势反抗，必须 <= 实体 × 30%
   - 做空：上影线是顺势信号（越长越好，不限）；下影线是逆势反抗，必须 <= 实体 × 30%
7. 所有信号均基于【已收盘】K 线，收盘确认后才生效
8. （v3.4 / 2026-12-19，v3.5 扩展到加仓）开仓/加仓前置过滤——满足开仓或加仓信号后、真正下单前
   再确认，不满足则放弃本次开仓或加仓。开仓与加仓共用同一实现 _entry_filters，口径完全一致：
   - 资金费率：做多时当前费率 >= +0.01% 不做多；做空时当前费率 <= -0.01% 不做空；
     费率取不到时放行（避免接口抖动误伤）。
   - 止损空间：价格距全平线 MA120 的绝对距离超过币种上限则不做
     （BTC>1500U / ETH>80U / SOL>1.5U），止损空间太大不做。

## 持仓管理（动态止盈 + 中继加仓，v2.3）
所有判断基于【已收盘】15分钟K线，状态从订单 tag 重建（云端无状态）：
- 全平线：最新K线【最高/最低价】触碰【最新】MA120（随行情滚动）-> 立即全部平仓，
         不等收盘、不看实体（v2.4）；最高优先级
- 横盘减半（MACUT1）：最近 ma_flat_bars(10) 根收盘价极差 ≤ 容忍度 = 新的横盘
                     -> 减半；每次重新起算，可无限次重复
- 破MA20减半（MACUT20）：实体反向跌破/涨破【最新】MA20，且距上次动作走够冷却根数
                        -> 减半；可无限次重复
- 触碰MA60减半（MACUT60，v3.3）：最新K线最高/最低价触碰【最新】MA60，不等收盘、不看盈亏
                        -> 立即减半（止盈止损都适用）；距上次动作走够 ma_cut60_cooldown 根，
                        可无限次重复；优先级紧跟MA120全平
- 大K后反转减半（MACUTBIG，v2.9）：倒数第二根为实体涨跌幅≥10%的大阳/大阴线，
                    且最新一根（已收盘）出现衰竭反转——大阳后收阴线/十字星，或大阴后收阳线/十字星
                    -> 立即减半；距上次动作走够 ma_bigk_cooldown 根才认可，可无限次重复
- 长影线减半（MACUTWICK，v3.7）：以【已收盘】15分钟K线为准，做多收出长上影线、
                    做空收出长下影线 -> 立即减半，不看盈亏。
                    长影线口径（三条同时满足）：影线 >= 实体×2.0 且 >= 全幅×65%
                    且 >= 截至上一根已收盘K线的ATR(14)×1.0；
                    距上次动作走够 ma_wick_cooldown(3) 根，可无限次重复
- 同向信号加仓（MAADD，v3.0）：持仓中最近 ma_add_lookback(默认3) 根已收盘K线内
                    任意一根出现同方向开仓信号（与开仓同一套判定）：
                    v3.6 起，加仓实体门槛同样改为动态（近10根平均实体×2，与开仓完全一致），
                    且不校验影线（开仓的方向相关影线限制只作用于新开仓）
                    -> 加仓现有数量的1倍（仓位翻倍，如 0.1→0.2）；
                    前提：加仓后三币种总风险仍 ≤ 权益×10%，超预算则缩减/放弃；
                    距上次动作需走够 ma_add_bars(10) 根冷却才认可为新信号。
                    v2.7 仅认最新一根收盘信号，v3.0 回溯多根以防信号被后续小K线顶掉。
                    v3.5 起：加仓还须通过第8条两道前置过滤（资金费率 + 止损空间MA120距离），
                    与开仓共用 _entry_filters 同一实现，不满足则放弃本次加仓。
- 取消保本损：离场完全交给 MA120 全平 + 两条可重复的减半规则

## 仓位管理（用户规则，v2.8 共享风险池）
- 逐仓 + 高杠杆，单笔止损金额 = 名义 × 止损距离
- 仓位按止损空间倒推：notional = 风险预算 / 止损距离
- 三币种共享一个全局池 equity × ma_global_risk_pct（10%），先到先得；
  单币种占用上限 equity × ma_per_symbol_risk_pct（5%）——谁先有信号谁先占用，
  单币永不超过 5%；剩余额度留给后续满足条件的其它币种，其它币种一直无信号则该额度闲置观望。
  每品种可用预算 = min(单币上限 - 本币已占用, 全局池 - 三币种总占用)。
  （旧版 4:3:3 固定权重切分已废弃）

## 无状态说明（云端每轮全新容器）
所有状态从交易所数据重建：入场价/入场时间来自持仓接口，
减仓/加仓历史来自 MACUT1/MACUT20/MAADD 标记订单（按次数与时间），不依赖内存。
"""
import logging
import math

from strategies.base import Signal, Strategy
from strategies.indicators import atr, sma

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

        # ---------- 持仓管理优先（动态止盈/加仓） ----------
        if position["side"] in ("long", "short"):
            # live_bar=最新一根(可能未收盘)K线，用于 MA120"触碰即平"（不等收盘/不看实体）
            live_bar = ohlcv[-1]
            return self._manage(symbol, position, position["side"], price, equity,
                                closed, ma5, ma10, ma20, ma60, ma120, live_bar)

        # ---------- 开仓信号（v2 排列逻辑；与同向加仓共用 _entry_bar 逻辑，但参数各自独立） ----------
        # v3.6：实体门槛改为动态（近10根平均实体×2，_entry_bar 内部计算，body_thr 参数不再用于实体判定）；
        # 新开仓：方向相关影线校验（逆势影线 <= 实体×30%，顺势影线不限）；
        # 加仓（_manage 中 MAADD）传 check_wick=False，不校验影线，口径不变
        entry_side, base_reason, why = self._entry_bar(
            closed, ma5, ma10, ma20, ma60, ma120,
            body_thr=self.config.ma_big_body_pct, check_wick=True)
        if entry_side:
            return self._entry_signal(symbol, entry_side, equity, ma120[-1], base_reason)
        return Signal(symbol, "hold", 0, f"{'+'.join(why)} | {base_reason}")

    def _entry_bar(self, closed, ma5, ma10, ma20, ma60, ma120, idx=-1, body_thr=None, check_wick=False):
        """基于【已收盘】K线判断是否出现开仓信号（开仓与加仓共用判定框架，参数可不同）。

        判定项：大周期排列 + 发散 + 放量 + 实体 + 收盘站上/跌破五线 [+ 影线(仅开仓)]。
        返回 (side, base_reason, why_list)，side ∈ {'long','short',None}。

        idx: 评估 closed 中第 idx 根（-1=最新已收盘，默认；-2/-3=往前回溯）。
             v3.0 加仓回溯会用到 idx<-1；开仓仍用默认 -1，口径不变。
        body_thr: [v3.6 起废弃] 原固定实体门槛参数，仅为兼容保留签名，不再参与实体判定。
             实体门槛一律由 _entry_bar 内部按近 ma_body_avg_lookback 根平均实体 × ma_body_avg_mult 动态计算，
             开仓与加仓共用同一口径。
        check_wick: 是否校验影线（默认 False）。
             新开仓传 True：方向相关——做多限制上影线、做空限制下影线，
                 逆势影线 <= 实体长度 × ma_max_wick_ratio(30%)，顺势影线不限；
             加仓传 False：不校验影线，维持原口径。
        """
        if body_thr is None:
            body_thr = self.config.ma_big_body_pct
        closes = [float(b[4]) for b in closed]
        vols = [float(b[5]) for b in closed]
        # idx 越界保护：回溯根数超过历史长度时退回最新一根
        n = len(closed)
        if idx < -n:
            idx = -n
        last_close = closes[idx]
        m5, m10, m20, m60, m120 = ma5[idx], ma10[idx], ma20[idx], ma60[idx], ma120[idx]
        # 做多：120 最低、60 次低，5/10/20 集体在 60 之上
        bull = (m120 < m60) and (m60 < min(m5, m10, m20))
        # 做空：120 最高、60 次高，5/10/20 集体在 60 之下
        bear = (m120 > m60) and (m60 > max(m5, m10, m20))

        # 发散：短线集体与 MA60 的间距在扩大（不再依赖 5/10 内部顺序）
        # 相对 idx 取前一根：idx=-1 时为 ma5[-2]，与原逻辑一致
        ip = idx - 1
        gap_now = min(m5, m10, m20) - m60
        gap_prev = min(ma5[ip], ma10[ip], ma20[ip]) - ma60[ip]
        diverge_up = gap_now > gap_prev > 0

        gap_now_d = m60 - max(m5, m10, m20)
        gap_prev_d = ma60[ip] - max(ma5[ip], ma10[ip], ma20[ip])
        diverge_down = gap_now_d > gap_prev_d > 0

        # 实体（v3.6：动态门槛 = 最近 ma_body_avg_lookback 根已收盘K线平均实体 × ma_body_avg_mult）
        # 最近10根K线实体涨跌幅绝对值的均值 × 2 倍；当前K线实体涨跌幅（绝对值）达到该门槛才算有效阳线/阴线。
        # 基准窗口不含当前信号K线本身（closed[idx-lookback:idx]），避免信号K线自我拉高均值。
        last_o = float(closed[idx][1])
        body_pct = (last_close - last_o) / last_o if last_o > 0 else 0
        body_lb = self.config.ma_body_avg_lookback
        body_win = closed[idx - body_lb:idx] if body_lb > 0 else []
        abs_bodies = []
        for bb in body_win:
            bo, bc = float(bb[1]), float(bb[4])
            if bo > 0:
                abs_bodies.append(abs((bc - bo) / bo))
        avg_body = (sum(abs_bodies) / len(abs_bodies)) if abs_bodies else 0.0
        dyn_body_thr = avg_body * self.config.ma_body_avg_mult
        big_bull = body_pct >= dyn_body_thr
        big_bear = -body_pct >= dyn_body_thr

        # 影线（方向相关，仅开仓校验，check_wick=True 时生效）：
        #   顺势影线 = 趋势延续信号，越长越好，不限制：
        #     做空(阴线)的上影线(high-open)、做多(阳线)的下影线(open-low)
        #   逆势影线 = 反抗信号，必须短，<= 实体长度 × ma_max_wick_ratio（默认 0.30）：
        #     做空的下影线(close-low)、做多的上影线(high-close)
        #   只要逆势影线那一侧超限即放弃；顺势侧任意长都放行。
        bar_h = float(closed[idx][2])
        bar_l = float(closed[idx][3])
        body_len = abs(last_close - last_o)
        upper_wick = max(0.0, bar_h - max(last_o, last_close))
        lower_wick = max(0.0, min(last_o, last_close) - bar_l)
        up_ratio = (upper_wick / body_len) if body_len > 0 else float("inf")   # 上影/实体
        dn_ratio = (lower_wick / body_len) if body_len > 0 else float("inf")   # 下影/实体
        # 做多：上影是逆势，限制；做空：下影是逆势，限制
        long_wick_ok = body_len > 0 and up_ratio <= self.config.ma_max_wick_ratio
        short_wick_ok = body_len > 0 and dn_ratio <= self.config.ma_max_wick_ratio
        wick_pass_long = long_wick_ok if check_wick else True
        wick_pass_short = short_wick_ok if check_wick else True

        lookback = self.config.ma_vol_lookback
        avg_vol = (sum(vols[idx - lookback:idx]) / lookback) if len(vols[:idx]) >= lookback else 0
        vol_burst = avg_vol > 0 and vols[idx] >= self.config.ma_vol_mult * avg_vol

        # 实体收盘位置（v2.1）：做多收盘须站上全部五线，做空收盘须跌破全部五线
        five_max = max(m5, m10, m20, m60, m120)
        five_min = min(m5, m10, m20, m60, m120)
        close_above_five = last_close > five_max
        close_below_five = last_close < five_min

        wick_txt = (f"上影{up_ratio*100:.0f}%/下影{dn_ratio*100:.0f}%" if body_len > 0 else "影线∞")
        base_reason = (
            f"MA5={m5:.2f} MA10={m10:.2f} MA20={m20:.2f} MA60={m60:.2f} MA120={m120:.2f} "
            f"实体={body_pct*100:.2f}%(门槛{dyn_body_thr*100:.2f}%=近{body_lb}根均{avg_body*100:.2f}%×{self.config.ma_body_avg_mult:g}) {wick_txt} 量比={vols[idx]/avg_vol:.1f}x "
            f"收盘={'站上五线' if close_above_five else ('跌破五线' if close_below_five else '五线内')}"
            if avg_vol > 0 else "均量=0"
        )

        side = None
        if bull and diverge_up and big_bull and vol_burst and close_above_five and wick_pass_long:
            side = "long"
        elif bear and diverge_down and big_bear and vol_burst and close_below_five and wick_pass_short:
            side = "short"

        why = []
        if bull:
            why.append("三线集体在60上方" + ("" if diverge_up else "(未发散)"))
            if not close_above_five:
                why.append("收盘未站上五线")
            if not wick_pass_long:
                why.append(f"上影超限({up_ratio*100:.0f}%>实体×{self.config.ma_max_wick_ratio*100:.0f}%)")
        elif bear:
            why.append("三线集体在60下方" + ("" if diverge_down else "(未发散)"))
            if not close_below_five:
                why.append("收盘未跌破五线")
            if not wick_pass_short:
                why.append(f"下影超限({dn_ratio*100:.0f}%>实体×{self.config.ma_max_wick_ratio*100:.0f}%)")
        else:
            why.append("无大周期排列")
        return side, base_reason, why

    # ---------- 开仓/加仓共用前置过滤（v3.4 引入，v3.5 扩展到加仓） ----------

    def _entry_filters(self, symbol: str, side: str, price_now: float, ma120: float):
        """满足开仓/加仓信号后、真正下单前再确认的两道过滤，开仓与加仓共用同一实现，口径完全一致。

        返回 (funding_rate, block_reason)：block_reason 为 None 表示放行，否则为拦截原因。
        1) 资金费率：做多时费率 >= +limit 放弃、做空时费率 <= -limit 放弃；取不到费率(None)放行，
           避免接口抖动误伤。
        2) 止损空间：价格距全平线 MA120 的绝对距离超过币种上限则放弃（止损空间太大不做）。
        """
        funding_rate = self.exchange.get_funding_rate(symbol)
        if funding_rate is not None:
            limit = self.config.ma_funding_rate_limit
            if side == "long" and funding_rate >= limit:
                return (funding_rate,
                        f"资金费率过高({funding_rate*100:.4f}% >= +{limit*100:.2f}%)，不做多")
            if side == "short" and funding_rate <= -limit:
                return (funding_rate,
                        f"资金费率过低({funding_rate*100:.4f}% <= -{limit*100:.2f}%)，不做空")
        gap_max = self.config.ma_stop_gap_max.get(symbol)
        gap_abs = abs(price_now - ma120)
        if gap_max is not None and gap_abs > gap_max:
            return (funding_rate,
                    f"止损空间过大(现价{price_now:.2f}距MA120={ma120:.2f}相差{gap_abs:.2f}"
                    f">{gap_max:.2f})，不做")
        return (funding_rate, None)

    # ---------- 开仓：按止损空间倒推仓位 ----------

    def _entry_signal(self, symbol: str, side: str, equity: float,
                      ma120: float, base_reason: str) -> Signal:
        # 止损线 = MA120 本身（触碰即全平）；最小距离用 ma_stop_below 兜底
        stop = ma120
        price_now = self.exchange.get_ticker_price(symbol)
        if price_now <= 0:
            return Signal(symbol, "hold", 0, "无法获取现价")

        # ===== 开仓前置过滤（v3.4 引入，v3.5 起与加仓共用 _entry_filters 同一实现）=====
        funding_rate, block_reason = self._entry_filters(symbol, side, price_now, stop)
        if block_reason:
            return Signal(symbol, "hold", 0, block_reason)

        dist = abs(price_now - stop) / price_now
        dist = max(dist, self.config.ma_stop_below)  # 防止贴着 MA120 时仓位爆炸
        if dist <= 0.001:
            return Signal(symbol, "hold", 0, "止损空间过小，放弃")

        budget = self._risk_budget(equity, symbol)
        if budget <= 0:
            return Signal(symbol, "hold", 0,
                          f"共享风险池无可用额度(单币上限{self.config.ma_per_symbol_risk_pct*100:.0f}%"
                          f"/全局池{self.config.ma_global_risk_pct*100:.0f}%已占满)，不开新仓")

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
        fr_txt = f"{funding_rate*100:+.4f}%" if funding_rate is not None else "N/A"
        reason = (f"{side}开仓: 大周期排列+发散+{'阳' if side=='long' else '阴'}线放量 | "
                  f"全平线MA120={stop:.2f} 距离={dist*100:.1f}% 资金费率={fr_txt} 仓位={contracts}张 "
                  f"止损金额≈{actual_risk:.0f}U")
        logger.info(f"[{symbol}] {reason}")
        return Signal(symbol, side, amount, reason)

    def _risk_budget(self, equity: float, symbol: str) -> float:
        """v2.8 共享风险池：全局池 equity×10% 三币种共用，单币种上限 equity×5%，先到先得。

        规则（用户定义）：
        - 全局池 = equity × ma_global_risk_pct（10%），三币种共享；
        - 单币种占用上限 = equity × ma_per_symbol_risk_pct（5%），谁先有信号谁先占用；
        - 剩余额度留给后续满足条件的币种开仓；若其它币种一直无信号，这部分额度闲置观望，
          不会强行分配给本品种（即单币永远不会突破 5%）；
        - 本品种可用预算 = min(单币上限 - 本品种已占用, 全局池 - 三币种总占用)。
        占用口径沿用 ma_est_risk_per_pos（每仓按名义×该比例估算风险）。
        """
        pool = equity * self.config.ma_global_risk_pct                 # 全局池 10%
        per_cap = equity * self.config.ma_per_symbol_risk_pct          # 单币上限 5%
        total_occupied = 0.0
        own_occupied = 0.0
        try:
            for pos in self.exchange.get_all_positions():
                entry = float(pos.get("entry") or 0)
                occ = abs(pos.get("amount", 0)) * entry * self.config.ma_est_risk_per_pos
                total_occupied += occ
                if pos.get("symbol") == symbol:
                    own_occupied += occ
        except Exception as e:
            logger.warning(f"计算已占用风险预算失败（按0处理）: {e}")
        budget = min(per_cap - own_occupied, pool - total_occupied)
        return max(0.0, budget)

    # ---------- 持仓管理：动态止盈 + 趋势中继加仓（v2.3） ----------
    #
    # 设计要点（全部基于【已收盘】K线 + 从订单 tag 重建状态，适配云端无状态）：
    # 1) MA120 全平：每轮用【最新】MA120（随行情滚动），最新K线最高/最低价触碰即全平，
    #    不等收盘、不看实体（v2.4），最高优先级。
    # 2) 横盘减半（MACUT1）：最近 ma_flat_bars 根实体收盘价极差 ≤ ma_flat_tolerance 视为
    #    "新的横盘"，每次重新起算、可无限次触发；靠"距上次减仓已走够 ma_flat_bars 根"防重复。
    # 3) 破MA20减半（MACUT20）：实体反向跌破/涨破【最新】MA20，可无限次；靠"上次减仓后
    #    先横盘整理再实体突破"确认，避免一根K线内连续减。
    # 3.2) 触碰MA60减半（MACUT60，v3.3）：最新K线最高/最低价触碰【最新】MA60即减半，
    #     不等收盘、不看盈亏（止盈止损都适用），优先级紧跟MA120全平；靠 ma_cut60_cooldown 冷却。
    # 4) 中继加仓（MAADD）：浮盈 + 顺方向走过一段 + 一段横盘整理 + 整理后第一根
    #    "站上/跌破五线的带量中大K线"收盘 -> 加仓到当前仓位的 1.5 倍。
    #    加仓后 last_action_ts 更新，需重新走够根数才会再次加仓。

    def _manage(self, symbol: str, position: dict, side: str,
                price: float, equity: float, closed: list,
                ma5: list, ma10: list, ma20: list, ma60: list, ma120: list,
                live_bar: list = None) -> Signal:
        entry = float(position.get("entry") or 0)
        since = int(position.get("since") or 0)
        amount = float(position.get("amount") or 0)
        last_close = float(closed[-1][4])

        m5, m10, m20, m60, m120 = ma5[-1], ma10[-1], ma20[-1], ma60[-1], ma120[-1]
        tf_ms = TF_MS.get(self.config.timeframe, 900_000)
        now = self._now_ms()

        # 距上次任意减仓/加仓动作走过的K线根数（无状态：从订单 tag 重建）
        last_ts = self.exchange.last_action_ts(symbol, since)
        bars_since_action = (now - last_ts) / tf_ms if last_ts > 0 else 9999
        cut1_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG1)
        cut20_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG20)
        cut60_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG60)
        bigk_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG_BIGK)
        wick_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG_WICK)
        add_n = self.exchange.count_cut_tags(symbol, since, self.exchange.CUT_TAG_ADD)

        # ===== 1) MA120 全平（最高优先级，每轮用最新 MA120） =====
        # v2.4：由"实体收盘突破"改为"触碰即平"——不等收盘、不看实体。
        # 用最新一根K线(可能未收盘)的最高/最低价触碰 MA120 即触发；
        # live_bar 缺失时退化为用实时价 price 判断，仍不看实体。
        live_low = float(live_bar[3]) if live_bar and len(live_bar) > 3 else price
        live_high = float(live_bar[2]) if live_bar and len(live_bar) > 2 else price
        if side == "long" and live_low <= m120:
            return Signal(symbol, "flat", 0,
                          f"多仓全平: 最低价触碰最新MA120({live_low:.2f}<={m120:.2f})")
        if side == "short" and live_high >= m120:
            return Signal(symbol, "flat", 0,
                          f"空仓全平: 最高价触碰最新MA120({live_high:.2f}>={m120:.2f})")

        # ===== 1.2) 触碰 MA60 减半（MACUT60，v3.3） =====
        # 用最新一根K线(可能未收盘)的最高/最低价触碰【最新】MA60 即减半，不等收盘、不看实体、不看盈亏。
        # 止盈止损都适用：只要触碰就减，与 floating_profit 无关。
        # 做多：最低价跌到/跌破 MA60(live_low<=m60)；做空：最高价涨到/涨破 MA60(live_high>=m60)。
        # 冷却 bars_since_action>=ma_cut60_cooldown 防同一段行情每5分钟反复触碰重复减，可无限次重复。
        # 优先级紧跟 MA120 全平：MA120 全平先判（更极端），未全平才看 MA60 减半。
        touch60 = ((side == "long" and live_low <= m60) or
                   (side == "short" and live_high >= m60))
        if touch60 and bars_since_action >= self.config.ma_cut60_cooldown:
            sig = self._cut(symbol, side, amount, self.config.ma_cut60_ratio,
                            self.exchange.CUT_TAG60,
                            f"{'多' if side=='long' else '空'}仓"
                            f"{'最低' if side=='long' else '最高'}价触碰最新MA60"
                            f"({(live_low if side=='long' else live_high):.2f}"
                            f"{'<=' if side=='long' else '>='}{m60:.2f})减半(第{cut60_n+1}次)")
            if sig:
                return sig

        # ===== 1.5) 大K线后反转减半（MACUTBIG，v2.9） =====
        # 倒数第二根为实体涨跌幅≥ma_bigk_pct(默认10%)的大阳/大阴线，且最新一根已收盘K线出现衰竭反转：
        #   大阳线后收阴线或十字星 -> 减半；大阴线后收阳线或十字星 -> 减半。
        # 用 closed[-2]/closed[-1] 两根【已收盘】K线判定（closed 已剔除最新未收盘那根）。
        # 实体涨跌幅 = (close-open)/open；十字星实体涨跌幅绝对值 ≤ ma_doji_pct(默认0.2%)。
        # 冷却 ma_bigk_cooldown 根防同一段行情每根K线重复减，可无限次重复。
        if len(closed) >= 2 and bars_since_action >= self.config.ma_bigk_cooldown:
            big_bar = closed[-2]
            conf_bar = closed[-1]
            big_o, big_c = float(big_bar[1]), float(big_bar[4])
            conf_o, conf_c = float(conf_bar[1]), float(conf_bar[4])
            big_body = (big_c - big_o) / big_o if big_o > 0 else 0.0
            conf_body = (conf_c - conf_o) / conf_o if conf_o > 0 else 0.0
            doji = abs(conf_body) <= self.config.ma_doji_pct
            # 大阳线：实体涨幅≥10%；大阴线：实体跌幅≥10%
            big_bull = big_body >= self.config.ma_bigk_pct
            big_bear = -big_body >= self.config.ma_bigk_pct
            # 反转型：大阳后收阴/十字星；大阴后收阳/十字星
            reverse_after_bull = conf_body < 0 or doji
            reverse_after_bear = conf_body > 0 or doji
            if (big_bull and reverse_after_bull) or (big_bear and reverse_after_bear):
                kword = "大阳" if big_bull else "大阴"
                cword = "十字星" if doji else ("阴线" if conf_body < 0 else "阳线")
                reason = (f"{kword}线(实体{big_body*100:.1f}%)后收{cword}"
                          f"(实体{conf_body*100:.2f}%)反转减半(第{bigk_n+1}次)")
                sig = self._cut(symbol, side, amount, self.config.ma_bigk_ratio,
                                self.exchange.CUT_TAG_BIGK, reason)
                if sig:
                    return sig

        # ===== 1.6) 长影线减半（MACUTWICK，v3.7，以【已收盘】15m K线为准） =====
        # 做多收出长上影线 / 做空收出长下影线 -> 减半仓，不看盈亏（与 MA60 触碰减半同级）。
        # 三条同时满足，避免小实体、上下双长影或波动噪声误判：
        #   1) 影线 >= 实体 × ma_wick_body_mult(2.0)
        #   2) 影线 >= 全幅(high-low) × ma_wick_range_ratio(0.65)
        #   3) 影线 >= 截至上一根已收盘K线的 ATR(14) × ma_wick_atr_mult(1.0)
        # 用 closed[-1]（已剔除未收盘那根），收盘确认后才生效；
        # 冷却 ma_wick_cooldown(3) 根防同一段行情连续减仓，可无限次重复。
        if bars_since_action >= self.config.ma_wick_cooldown:
            wbar = closed[-1]
            wo, wh, wl, wc = [float(wbar[k]) for k in (1, 2, 3, 4)]
            w_body = abs(wc - wo)
            w_range = wh - wl
            w_upper = max(0.0, wh - max(wo, wc))
            w_lower = max(0.0, min(wo, wc) - wl)
            w_len = w_upper if side == "long" else w_lower
            atr_p = self.config.ma_wick_atr_period
            if len(closed) > atr_p + 1:
                atr_vals = atr([float(b[2]) for b in closed],
                               [float(b[3]) for b in closed],
                               [float(b[4]) for b in closed], atr_p)
                w_atr = atr_vals[-2]  # 截至上一根已收盘K线，不含当前信号K线
            else:
                w_atr = 0.0
            if (w_body > 0 and w_range > 0 and w_atr > 0
                    and w_len >= w_body * self.config.ma_wick_body_mult
                    and w_len >= w_range * self.config.ma_wick_range_ratio
                    and w_len >= w_atr * self.config.ma_wick_atr_mult):
                wname = "上影" if side == "long" else "下影"
                reason = (f"15m收盘{'多' if side=='long' else '空'}仓长{wname}线"
                          f"({wname}/实体={w_len/w_body:.1f}x, "
                          f"{wname}/全幅={w_len/w_range*100:.0f}%, "
                          f"{wname}/ATR={w_len/w_atr:.1f}x)减半(第{wick_n+1}次)")
                sig = self._cut(symbol, side, amount, self.config.ma_wick_ratio,
                                self.exchange.CUT_TAG_WICK, reason)
                if sig:
                    return sig

        # 实体方向（顺着持仓方向为"顺势"）
        body_up = side == "long" and last_close > entry
        body_down = side == "short" and last_close < entry
        floating_profit = (side == "long" and price > entry) or (side == "short" and price < entry)

        # "新的横盘"判定：最近 ma_flat_bars 根收盘价极差 ≤ 容忍度
        n = self.config.ma_flat_bars
        recent = [float(b[4]) for b in closed[-n:]] if len(closed) >= n else []
        is_new_flat = bool(recent) and (max(recent) - min(recent)) / recent[-1] <= self.config.ma_flat_tolerance

        # ===== 2) 横盘减半（MACUT1，无限次，每次重新起算） =====
        if is_new_flat and bars_since_action >= n:
            sig = self._cut(symbol, side, amount, self.config.ma_cut1_ratio,
                            self.exchange.CUT_TAG1,
                            f"新横盘{n}根减半(第{cut1_n+1}次)")
            if sig:
                return sig

        # ===== 3) 破MA20减半（MACUT20，无限次） =====
        # 要求：距上次动作走够冷却根数 + 本轮实体反向突破 MA20
        cooldown = self.config.ma_break20_cooldown
        break20 = (side == "long" and last_close < m20) or (side == "short" and last_close > m20)
        if break20 and bars_since_action >= cooldown:
            sig = self._cut(symbol, side, amount, self.config.ma_cut2_ratio,
                            self.exchange.CUT_TAG20,
                            f"实体{'跌破' if side=='long' else '涨破'}最新MA20减半(第{cut20_n+1}次)")
            if sig:
                return sig

        # ===== 4) 同方向信号加仓（v3.0：最近N根收盘内出现同向开仓信号 → 加仓现有量的1倍，即翻倍） =====
        # v3.0 改动（2026-12-11）：原 v2.7 只认【最新一根已收盘K线】的信号，导致完整做空/做多信号K线
        #   被后续1-2根小K线顶掉后错过加仓。现改为回溯最近 ma_add_lookback(默认3) 根已收盘K线，
        #   任意一根出现完整同向信号即加仓（复用 _entry_bar 的 idx 参数；但参数独立，见下）。
        #   取最近一根命中的信号用于 reason 展示；按"从新到旧"顺序，最新优先。
        # 触发口径：大周期排列+发散+放量+实体+收盘站上/跌破五线，与开仓共用 _entry_bar；
        #   ★v3.6 起加仓实体门槛改为动态（近10根平均实体×2，与开仓完全一致），不校验影线；
        #     开仓的方向相关影线限制(逆势<=实体×30%)只作用于新开仓。
        # 只要当前持仓方向 = 回溯窗口内某根的开仓信号方向，就加仓：目标 = 现有 × 2
        #   （加仓量 = 现有量的1倍，如 BTC 0.1 → 0.2）。
        # 约束（v2.8 共享风险池）：加仓后本品种占用仍须 ≤ 权益×ma_per_symbol_risk_pct(5%)，
        #   且三币种总占用 ≤ 权益×ma_global_risk_pct(10%)；
        #   _risk_budget 返回 min(单币上限-本币占用, 全局池-三币种总占用)，
        #   超预算则按剩余预算缩减加仓量，无余量则放弃。
        # 冷却：沿用 ma_add_bars（加仓后 last_action_ts 更新，需重新走够根数才算新的独立信号，
        #   防止同一段行情里反复翻倍）。注意冷却仍以"距上次动作"计，与回溯窗口相互独立。
        lookback_bars = max(1, int(self.config.ma_add_lookback))
        entry_side, entry_reason, hit_idx = None, "", 0
        for j in range(lookback_bars):
            idx = -1 - j
            s, r, _w = self._entry_bar(closed, ma5, ma10, ma20, ma60, ma120, idx=idx,
                                       body_thr=self.config.ma_add_body_pct, check_wick=False)
            if s == side:
                entry_side, entry_reason, hit_idx = s, r, j + 1
                break
        if entry_side == side and bars_since_action >= self.config.ma_add_bars:
            if hit_idx > 1:
                entry_reason = f"[回溯第{hit_idx}根收盘信号] {entry_reason}"
            price_now = self.exchange.get_ticker_price(symbol) or price
            # ===== v3.5 加仓前置过滤（与开仓共用 _entry_filters，口径完全一致）=====
            # 做多加仓费率>=+limit / 做空加仓费率<=-limit 不加；现价距MA120超过币种上限不加。
            fr_add, block_reason = self._entry_filters(symbol, side, price_now, m120)
            if block_reason:
                logger.info(f"[{symbol}] 同向信号加仓被前置过滤拦截: {block_reason}")
                return Signal(symbol, "hold", 0, f"加仓前置过滤拦截: {block_reason}")
            fr_txt = f"{fr_add*100:+.4f}%" if fr_add is not None else "N/A"
            target = amount * 2.0   # 翻倍：加仓量 = 现有量的1倍
            budget = self._risk_budget(equity, symbol)   # 该品种剩余预算（份额 - 已占用）
            add_qty = target - amount
            add_risk = add_qty * price_now * self.config.ma_est_risk_per_pos
            if budget <= 0 or add_risk > budget:
                # 超预算：按剩余预算缩减加仓量；缩减后无余量则放弃加仓
                allow_qty = budget / (price_now * self.config.ma_est_risk_per_pos) if budget > 0 else 0.0
                try:
                    cs = float(self.exchange.ex.market(symbol).get("contractSize") or 1)
                except Exception:
                    cs = 1.0
                target = int((amount + allow_qty) / cs) * cs
                if target <= amount:
                    reason = (f"同向信号加仓被共享风险池拦截: 翻倍需追加风险≈{add_risk:.0f}U，"
                              f"但剩余预算≈{max(budget, 0):.0f}U "
                              f"(单币≤权益×{self.config.ma_per_symbol_risk_pct*100:.0f}%/全局≤"
                              f"{self.config.ma_global_risk_pct*100:.0f}%)，放弃")
                    logger.info(f"[{symbol}] {reason}")
                    return Signal(symbol, "hold", 0, reason)
                reason = (f"同向信号加仓(第{add_n+1}次,受总风险预算缩减): {entry_reason} 资金费率={fr_txt}; "
                          f"{amount:.4f}->{target:.4f} 剩余预算≈{budget:.0f}U")
            else:
                reason = (f"同向信号加仓(第{add_n+1}次): {entry_reason} 资金费率={fr_txt}; "
                          f"{amount:.4f}->{target:.4f}")
            logger.info(f"[{symbol}] {reason}")
            return Signal(symbol, side, target, reason, tag=self.exchange.CUT_TAG_ADD)

        note = (f"横盘减{cut1_n}次/破MA20减{cut20_n}次/触MA60减{cut60_n}次/"
                f"大K减{bigk_n}次/长影减{wick_n}次/加仓{add_n}次; "
                f"距上次动作{bars_since_action:.0f}根; "
                f"{'新横盘' if is_new_flat else '非横盘'}; 等MA120全平/MA60触碰减半")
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
