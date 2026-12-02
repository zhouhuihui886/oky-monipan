"""策略基类与信号定义。

策略只负责「想要什么仓位」，不负责下单。下单与风控由引擎统一处理。
这样替换策略时不需要改动交易和风控代码。
"""
from dataclasses import dataclass

from config import Config
from exchange import OkxExchange


@dataclass
class Signal:
    symbol: str
    # hold=不操作；flat=清仓；long/short=目标方向与数量
    side: str
    amount: float = 0.0
    reason: str = ""
    # 订单标记（如 MACUT=横盘减仓单），透传给交易所，用于无状态识别减仓历史
    tag: str = ""


class Strategy:
    name = "base"

    def __init__(self, config: Config, exchange: OkxExchange):
        self.config = config
        self.exchange = exchange

    def compute_signal(self, symbol: str, ohlcv: list, position: dict, equity: float) -> Signal:
        raise NotImplementedError

    def unit_amount(self, price: float) -> float:
        """按配置的名义价值折算基础币数量。"""
        return self.config.order_notional / price if price > 0 else 0.0
