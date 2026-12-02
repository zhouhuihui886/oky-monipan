"""配置加载：从 .env 读取，集中管理所有参数。"""
import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()


def _get(key: str, default: str = "") -> str:
    return os.getenv(key, default)


def _get_int(key: str, default: int) -> int:
    try:
        return int(_get(key, str(default)))
    except ValueError:
        return default


def _get_float(key: str, default: float) -> float:
    try:
        return float(_get(key, str(default)))
    except ValueError:
        return default


def _get_bool(key: str, default: bool) -> bool:
    v = _get(key, str(default)).lower()
    return v in ("true", "1", "yes", "on")


def _parse_anchors(raw: str) -> dict:
    """解析固定锚点配置，格式：SYMBOL=PRICE,SYMBOL=PRICE"""
    result = {}
    for item in raw.split(","):
        item = item.strip()
        if "=" in item:
            sym, price = item.split("=", 1)
            try:
                result[sym.strip()] = float(price.strip())
            except ValueError:
                continue
    return result


@dataclass
class Config:
    # OKX 凭证
    api_key: str = field(default_factory=lambda: _get("OKX_API_KEY"))
    api_secret: str = field(default_factory=lambda: _get("OKX_API_SECRET"))
    api_passphrase: str = field(default_factory=lambda: _get("OKX_API_PASSPHRASE"))

    # 交易品种
    symbols: list = field(default_factory=lambda: [
        s.strip() for s in _get("SYMBOLS", "BTC/USDT:USDT").split(",") if s.strip()
    ])

    # 策略
    strategy: str = field(default_factory=lambda: _get("STRATEGY", "grid").lower())

    # K线
    timeframe: str = field(default_factory=lambda: _get("TIMEFRAME", "5m"))
    ohlcv_limit: int = field(default_factory=lambda: _get_int("OHLCV_LIMIT", 100))
    loop_interval: int = field(default_factory=lambda: _get_int("LOOP_INTERVAL_SEC", 60))

    # 仓位
    # 持仓模式：net=单向持仓（默认），hedge=双向持仓
    pos_mode: str = field(default_factory=lambda: _get("POS_MODE", "net").lower())
    leverage: int = field(default_factory=lambda: _get_int("LEVERAGE", 3))
    order_notional: float = field(default_factory=lambda: _get_float("ORDER_NOTIONAL_USDT", 500))

    # 网格
    grid_range_pct: float = field(default_factory=lambda: _get_float("GRID_RANGE_PCT", 0.05))
    grid_num: int = field(default_factory=lambda: _get_int("GRID_NUM", 10))
    grid_do_short: bool = field(default_factory=lambda: _get_bool("GRID_DO_SHORT", True))
    # 网格中轴锚定模式：
    #   current      = 用首次运行时的现价（本地常驻进程默认）
    #   kline_median = 用最近N根K线收盘价中位数（云端定时推荐，无状态、各轮一致）
    #   fixed        = 用 GRID_ANCHORS 里写死的固定价
    grid_anchor_mode: str = field(default_factory=lambda: _get("GRID_ANCHOR_MODE", "kline_median").lower())
    grid_anchor_lookback: int = field(default_factory=lambda: _get_int("GRID_ANCHOR_LOOKBACK", 24))
    grid_anchors: dict = field(default_factory=lambda: _parse_anchors(_get("GRID_ANCHORS", "")))

    # 趋势
    ema_fast: int = field(default_factory=lambda: _get_int("EMA_FAST", 20))
    ema_slow: int = field(default_factory=lambda: _get_int("EMA_SLOW", 60))
    rsi_period: int = field(default_factory=lambda: _get_int("RSI_PERIOD", 14))
    atr_period: int = field(default_factory=lambda: _get_int("ATR_PERIOD", 14))
    atr_stop_mult: float = field(default_factory=lambda: _get_float("ATR_STOP_MULT", 2.0))

    # 风控
    max_single_loss_pct: float = field(default_factory=lambda: _get_float("MAX_SINGLE_LOSS_PCT", 0.02))
    max_daily_loss_pct: float = field(default_factory=lambda: _get_float("MAX_DAILY_LOSS_PCT", 0.05))
    max_positions: int = field(default_factory=lambda: _get_int("MAX_POSITIONS", 3))
    max_daily_orders: int = field(default_factory=lambda: _get_int("MAX_DAILY_ORDERS", 50))

    # 安全：本程序仅支持模拟盘，任何情况下强制为 True
    simulated: bool = True

    def validate(self):
        """启动前校验配置。模拟盘是本程序的硬约束。"""
        if not self.api_key or self.api_key.startswith("你"):
            raise ValueError(
                "API 凭证未配置。请复制 .env.example 为 .env，"
                "并填入 OKX【模拟交易】页面创建的 Demo API Key。"
            )
        if not self.symbols:
            raise ValueError("SYMBOLS 不能为空")
        if self.strategy not in ("grid", "trend"):
            raise ValueError(f"不支持的策略: {self.strategy}，可选 grid / trend")
        if self.leverage < 1 or self.leverage > 20:
            raise ValueError("LEVERAGE 应在 1~20 之间")
        if self.order_notional <= 0:
            raise ValueError("ORDER_NOTIONAL_USDT 必须大于 0")
        if self.grid_num < 2:
            raise ValueError("GRID_NUM 至少为 2")
