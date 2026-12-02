"""等差网格策略。

以首次运行价格为中轴，按 GRID_RANGE_PCT / GRID_NUM 生成网格。
价格每下跌一格 -> 加一档多仓；每上涨一格 -> 减一档（并可反向开空）。
输出的是「目标仓位」，由引擎负责平滑调仓，天然过滤频繁微小信号。
"""
import logging
import math

from strategies.base import Signal, Strategy

logger = logging.getLogger(__name__)


class GridStrategy(Strategy):
    name = "grid"

    def __init__(self, config, exchange):
        super().__init__(config, exchange)
        self.centers: dict = {}  # symbol -> 网格中轴价

    def _resolve_center(self, symbol: str, ohlcv: list) -> float:
        """按锚定模式解析中轴价。云端定时任务用无状态模式，保证每轮结果一致。"""
        mode = self.config.grid_anchor_mode
        price = float(ohlcv[-1][4])

        if mode == "fixed" and symbol in self.config.grid_anchors:
            center = self.config.grid_anchors[symbol]
            logger.debug(f"[网格] {symbol} 使用固定锚点 = {center}")
            return center

        if mode == "kline_median":
            closes = sorted(float(b[4]) for b in ohlcv[-self.config.grid_anchor_lookback:])
            if closes:
                center = closes[len(closes) // 2]
                logger.debug(f"[网格] {symbol} K线中位数锚点 = {center}")
                return center

        # 默认 current：首次运行时用现价，常驻进程内存态
        if symbol not in self.centers:
            self.centers[symbol] = price
            logger.info(f"[网格] {symbol} 初始化中轴价 = {price}")
        return self.centers[symbol]

    def compute_signal(self, symbol: str, ohlcv: list, position: dict, equity: float) -> Signal:
        price = float(ohlcv[-1][4])
        if price <= 0:
            return Signal(symbol, "hold", 0, "无效价格")

        center = self._resolve_center(symbol, ohlcv)
        half = max(1, self.config.grid_num // 2)
        step = self.config.grid_range_pct / half
        if step <= 0:
            return Signal(symbol, "hold", 0, "网格间距无效")

        # 价格相对中轴的格数：下跌为正（做多），上涨为负（做空）
        # 注意取负号：价格低于中轴时 raw_level 为负，需翻转成做多档位
        raw_level = math.log(price / center) / math.log(1 + step)
        level = -int(round(raw_level))
        level = max(-half, min(half, level))

        unit = self.unit_amount(price)
        amount = abs(level) * unit
        if level > 0:
            side = "long"
        elif level < 0 and self.config.grid_do_short:
            side = "short"
        else:
            side, amount = "flat", 0.0

        reason = f"网格档位={level}, 中轴={center:.4f}, 现价={price:.4f}"
        return Signal(symbol, side, amount, reason)
