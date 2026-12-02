"""策略插件包：新增策略时在此注册即可被引擎加载。"""
from strategies.base import Strategy, Signal
from strategies.grid import GridStrategy
from strategies.trend import TrendStrategy
from strategies.ma_rank import MaRankStrategy

STRATEGY_REGISTRY = {
    "grid": GridStrategy,
    "trend": TrendStrategy,
    "ma": MaRankStrategy,
}


def build_strategy(name: str, config, exchange) -> Strategy:
    if name not in STRATEGY_REGISTRY:
        raise ValueError(f"未注册的策略: {name}，可选 {list(STRATEGY_REGISTRY.keys())}")
    return STRATEGY_REGISTRY[name](config, exchange)
