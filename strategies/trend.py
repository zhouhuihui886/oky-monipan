"""趋势跟踪策略：EMA 快慢线交叉 + RSI 过滤 + ATR 移动止损。"""
import logging

from strategies.base import Signal, Strategy
from strategies.indicators import ema, rsi, atr

logger = logging.getLogger(__name__)


class TrendStrategy(Strategy):
    name = "trend"

    def __init__(self, config, exchange):
        super().__init__(config, exchange)
        self.extreme: dict = {}  # symbol -> {'peak': 最高价, 'trough': 最低价}

    def compute_signal(self, symbol: str, ohlcv: list, position: dict, equity: float) -> Signal:
        closes = [float(b[4]) for b in ohlcv]
        highs = [float(b[2]) for b in ohlcv]
        lows = [float(b[3]) for b in ohlcv]
        price = closes[-1]

        fast = ema(closes, self.config.ema_fast)
        slow = ema(closes, self.config.ema_slow)
        rsi_vals = rsi(closes, self.config.rsi_period)
        atr_vals = atr(highs, lows, closes, self.config.atr_period)

        if len(fast) < self.config.ema_slow + 1 or len(slow) < 2:
            return Signal(symbol, "hold", 0, "数据不足，等待更多K线")

        golden = fast[-1] > slow[-1] and fast[-2] <= slow[-2]
        death = fast[-1] < slow[-1] and fast[-2] >= slow[-2]
        rsi_now = rsi_vals[-1]
        atr_now = atr_vals[-1]
        state = self.extreme.setdefault(symbol, {"peak": price, "trough": price})

        # ATR 移动止损优先于信号
        if position["side"] == "long":
            state["peak"] = max(state["peak"], price)
            stop_line = state["peak"] - atr_now * self.config.atr_stop_mult
            if atr_now > 0 and price < stop_line:
                return Signal(symbol, "flat", 0, f"ATR移动止损(多): {price:.2f} < {stop_line:.2f}")
        elif position["side"] == "short":
            state["trough"] = min(state["trough"], price)
            stop_line = state["trough"] + atr_now * self.config.atr_stop_mult
            if atr_now > 0 and price > stop_line:
                return Signal(symbol, "flat", 0, f"ATR移动止损(空): {price:.2f} > {stop_line:.2f}")

        amount = self.unit_amount(price)
        reason = f"EMA{self.config.ema_fast}={fast[-1]:.2f}, EMA{self.config.ema_slow}={slow[-1]:.2f}, RSI={rsi_now:.1f}"
        if golden and rsi_now < 70:
            state["peak"] = price
            return Signal(symbol, "long", amount, f"金叉开多 | {reason}")
        if death and rsi_now > 30:
            state["trough"] = price
            return Signal(symbol, "short", amount, f"死叉开空 | {reason}")
        return Signal(symbol, "hold", 0, f"无信号 | {reason}")
