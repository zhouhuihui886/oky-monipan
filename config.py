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


def _parse_symbol_weights(raw: str) -> dict:
    """解析币种风险预算权重，格式：SYMBOL=WEIGHT,SYMBOL=WEIGHT。
    例如 BTC=4,ETH=3,SOL=3 表示风险预算按 4:3:3 分配。"""
    result = {}
    for item in raw.split(","):
        item = item.strip()
        if "=" in item:
            sym, weight = item.split("=", 1)
            try:
                w = float(weight.strip())
                if w > 0:
                    result[sym.strip()] = w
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
    # 保证金模式：cross=全仓（默认），isolated=逐仓
    margin_mode: str = field(default_factory=lambda: _get("MARGIN_MODE", "cross").lower())
    leverage: int = field(default_factory=lambda: _get_int("LEVERAGE", 10))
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

    # 均线排列策略（ma）：MA5/10/20/60/120 + 放量突破
    # 中大阳/阴线定义：实体涨跌幅 >= ma_big_body_pct
    # 2026-12-14：开仓实体门槛由 1.0% 下调为 0.6%（仅新开仓生效；加仓 MAADD 沿用 ma_add_body_pct=1.0% 不变）
    ma_big_body_pct: float = field(default_factory=lambda: _get_float("MA_BIG_BODY_PCT", 0.006))
    # 同向信号加仓（MAADD）沿用的实体门槛：保持原 1.0% 不变，不随开仓门槛下调
    ma_add_body_pct: float = field(default_factory=lambda: _get_float("MA_ADD_BODY_PCT", 0.01))
    # 开仓逆势影线限制（仅新开仓校验，加仓不校验；2026-12-15 由"总影线<=实体30%"改为方向相关）：
    # 顺势影线不限（做多的下影线、做空的上影线——越长越好，是趋势延续信号）；
    # 逆势影线受限（做多的上影线、做空的下影线——反抗信号，必须 <= 实体长度 × ma_max_wick_ratio）
    # v3.2 / 2026-12-16：逆势影线上限由 0.20 放宽回 0.30（即最多不超过实体的30%）
    ma_max_wick_ratio: float = field(default_factory=lambda: _get_float("MA_MAX_WICK_RATIO", 0.30))
    # v3.6 / 2026-12-20：动态实体门槛——开仓/加仓的阳线/阴线实体涨跌幅绝对值，
    #   须 >= 最近 ma_body_avg_lookback 根已收盘K线实体涨跌幅绝对值的均值 × ma_body_avg_mult。
    #   取代原固定 ma_big_body_pct(开仓0.6%) / ma_add_body_pct(加仓1.0%)；基准窗口不含当前信号K线。
    ma_body_avg_lookback: int = field(default_factory=lambda: _get_int("MA_BODY_AVG_LOOKBACK", 10))
    ma_body_avg_mult: float = field(default_factory=lambda: _get_float("MA_BODY_AVG_MULT", 2.0))
    # 量能确认：当根成交量 >= 前 ma_vol_lookback 根均量 × ma_vol_mult
    ma_vol_mult: float = field(default_factory=lambda: _get_float("MA_VOL_MULT", 2.0))
    ma_vol_lookback: int = field(default_factory=lambda: _get_int("MA_VOL_LOOKBACK", 20))
    # 硬止损：多头 MA120×(1-ma_stop_below)，空头 MA120×(1+ma_stop_below)
    ma_stop_below: float = field(default_factory=lambda: _get_float("MA_STOP_BELOW", 0.025))
    # 横盘判定：持仓 >= ma_flat_bars 根K线 且 价格偏离入场价 <= ma_flat_tolerance
    ma_flat_bars: int = field(default_factory=lambda: _get_int("MA_FLAT_BARS", 10))
    ma_flat_tolerance: float = field(default_factory=lambda: _get_float("MA_FLAT_TOLERANCE", 0.005))
    # v2.8 共享风险池：全局池 = equity × ma_global_risk_pct（三币种共用，默认10%）
    ma_global_risk_pct: float = field(default_factory=lambda: _get_float("MA_GLOBAL_RISK_PCT", 0.10))
    # v2.8 单币种占用上限 = equity × ma_per_symbol_risk_pct（每个品种最多占5%）
    # 先到先得：谁先有信号谁先占用；未用额度留给后续有信号的品种，没信号的品种额度闲置观望
    ma_per_symbol_risk_pct: float = field(default_factory=lambda: _get_float("MA_PER_SYMBOL_RISK_PCT", 0.05))
    # 单仓风险占用的估计值（其他持仓的止损金额按名义 × 此比例估算）
    ma_est_risk_per_pos: float = field(default_factory=lambda: _get_float("MA_EST_RISK_PER_POS", 0.05))
    # [v2.8 起不再用于预算分配，保留仅为兼容旧 env] 旧版按 4:3:3 切分份额的权重配置
    ma_symbol_weights: dict = field(default_factory=lambda: _parse_symbol_weights(
        _get("MA_SYMBOL_WEIGHTS", "BTC/USDT:USDT=4,ETH/USDT:USDT=3,SOL/USDT:USDT=3")
    ))
    # 三级止盈减仓比例：横盘减半、破MA20减半（可各自无限次重复）
    ma_cut1_ratio: float = field(default_factory=lambda: _get_float("MA_CUT1_RATIO", 0.5))
    ma_cut2_ratio: float = field(default_factory=lambda: _get_float("MA_CUT2_RATIO", 0.5))
    # 破MA20减半后需走够的冷却根数：连续两次MACUT20减半之间至少间隔10根已收盘K线，可无限次重复
    ma_break20_cooldown: int = field(default_factory=lambda: _get_int("MA_BREAK20_COOLDOWN", 10))
    # v2.3：中继加仓——距上次减仓/加仓后需走够的根数（浮盈+横盘整理+带量突破五线）
    ma_add_bars: int = field(default_factory=lambda: _get_int("MA_ADD_BARS", 10))
    # v3.0：同向信号加仓的回溯窗口——最近 N 根【已收盘】15m K线中任意一根出现完整同向信号即可加仓，
    #   不再只认最新收盘那一根（避免信号K线被后续小K线顶掉而错过加仓）。默认 3 根。
    ma_add_lookback: int = field(default_factory=lambda: _get_int("MA_ADD_LOOKBACK", 3))
    # 中继加仓倍数：加仓后目标仓位 = 当前仓位 × 该倍数（默认 1.5，即加到 1.5 倍；可用 MA_ADD_MULTIPLIER 覆盖）
    ma_add_multiplier: float = field(default_factory=lambda: _get_float("MA_ADD_MULTIPLIER", 1.5))
    # v2.9 大K线后反转减半仓：15分钟K线实体涨跌幅绝对值 ≥ ma_bigk_pct 视为大K线
    ma_bigk_pct: float = field(default_factory=lambda: _get_float("MA_BIGK_PCT", 0.10))
    # 十字星判定：实体涨跌幅绝对值 ≤ ma_doji_pct（默认 0.2%）
    ma_doji_pct: float = field(default_factory=lambda: _get_float("MA_DOJI_PCT", 0.002))
    # 大K反转减仓比例（默认减半 0.5）
    ma_bigk_ratio: float = field(default_factory=lambda: _get_float("MA_BIGK_RATIO", 0.5))
    # 大K反转减半后需走够的冷却根数（默认 2 根，防同一段行情每根K线重复减）
    ma_bigk_cooldown: int = field(default_factory=lambda: _get_int("MA_BIGK_COOLDOWN", 2))
    # v3.3 触碰 MA60 减半仓：最新K线最高/最低价触碰最新MA60即减半，不等收盘、不看盈亏（止盈止损都适用）
    ma_cut60_ratio: float = field(default_factory=lambda: _get_float("MA_CUT60_RATIO", 0.5))
    # 触碰MA60减半后需走够的冷却根数（默认10根，防同一段行情每根K线反复触碰重复减）
    ma_cut60_cooldown: int = field(default_factory=lambda: _get_int("MA_CUT60_COOLDOWN", 10))
    # ---- v3.7 长影线减半仓（2026-12-26，以【已收盘】15分钟K线为准）----
    # 做多收出长上影线 / 做空收出长下影线 -> 减半仓；不看盈亏，与触碰MA60减半同级。
    # 三条同时满足（近12.5天1199根15mK线校准，约0.3~1.7次/天/币）：
    #   1) 影线长度 >= 实体长度 × ma_wick_body_mult（2.0，经典射击之星/锤子线口径）
    #   2) 影线长度 >= 全幅(high-low) × ma_wick_range_ratio（0.65，确保影线主导整根K线）
    #   3) 影线长度 >= 截至上一根已收盘K线的 ATR(14) × ma_wick_atr_mult（1.0，自适应三币种波动率）
    ma_wick_body_mult: float = field(default_factory=lambda: _get_float("MA_WICK_BODY_MULT", 2.0))
    ma_wick_range_ratio: float = field(default_factory=lambda: _get_float("MA_WICK_RANGE_RATIO", 0.65))
    ma_wick_atr_period: int = field(default_factory=lambda: _get_int("MA_WICK_ATR_PERIOD", 14))
    ma_wick_atr_mult: float = field(default_factory=lambda: _get_float("MA_WICK_ATR_MULT", 1.0))
    ma_wick_ratio: float = field(default_factory=lambda: _get_float("MA_WICK_RATIO", 0.5))
    # 长影线减半后需走够的冷却根数（默认3根=45分钟，防同一段行情连续减仓）
    ma_wick_cooldown: int = field(default_factory=lambda: _get_int("MA_WICK_COOLDOWN", 3))

    # ---- v3.4 开仓前置过滤（2026-12-19，满足开仓信号后、真正开仓前再确认）----
    # 资金费率阈值：做多时费率 >= +limit 放弃（避免高位付高额资金费）；
    #               做空时费率 <= -limit 放弃（避免空头付高额资金费）。
    # 0.0001 = 0.01%。取不到费率时不过滤（放行），避免接口抖动误伤开仓。
    ma_funding_rate_limit: float = field(default_factory=lambda: _get_float("MA_FUNDING_RATE_LIMIT", 0.0001))
    # 止损空间上限：开仓价距全平线 MA120 的绝对距离（美元）超过该币种上限则放弃，
    # 止损空间太大不做。与 ma_stop_below（最小距离兜底，防仓位爆炸）互为上下界，不冲突。
    ma_stop_gap_max: dict = field(default_factory=lambda: {
        "BTC/USDT:USDT": _get_float("MA_STOP_GAP_MAX_BTC", 1500.0),
        "ETH/USDT:USDT": _get_float("MA_STOP_GAP_MAX_ETH", 80.0),
        "SOL/USDT:USDT": _get_float("MA_STOP_GAP_MAX_SOL", 1.5),
    })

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
        if self.strategy not in ("grid", "trend", "ma"):
            raise ValueError(f"不支持的策略: {self.strategy}，可选 grid / trend / ma")
        if self.leverage < 1 or self.leverage > 50:
            raise ValueError("LEVERAGE 应在 1~50 之间")
        if self.order_notional <= 0:
            raise ValueError("ORDER_NOTIONAL_USDT 必须大于 0")
        if self.grid_num < 2:
            raise ValueError("GRID_NUM 至少为 2")
