"""风险管理：单笔限额、单日亏损熔断、持仓数量与下单次数限制。"""
import logging
from datetime import date

from config import Config

logger = logging.getLogger(__name__)


class RiskManager:
    def __init__(self, config: Config):
        self.config = config
        self.today = date.today()
        self.day_start_equity = 0.0
        self.daily_orders = 0
        self.halted = False
        self.halt_reason = ""

    def _roll_day(self, equity: float):
        """跨日重置风控计数。"""
        if date.today() != self.today:
            self.today = date.today()
            self.day_start_equity = equity
            self.daily_orders = 0
            self.halted = False
            self.halt_reason = ""
            logger.info("新交易日，风控计数已重置")

    def check_equity(self, equity: float):
        """检查账户权益是否触发单日亏损熔断。"""
        self._roll_day(equity)
        if self.day_start_equity <= 0:
            self.day_start_equity = equity
            logger.info(f"记录当日初始权益: {equity:.2f} USDT")
            return
        loss_pct = (self.day_start_equity - equity) / self.day_start_equity
        if loss_pct >= self.config.max_daily_loss_pct:
            self.halted = True
            self.halt_reason = (
                f"当日亏损 {loss_pct*100:.2f}% 达到阈值 "
                f"{self.config.max_daily_loss_pct*100:.1f}%，已停止交易"
            )
            logger.critical(self.halt_reason)

    def allow_order(self, equity: float, order_notional: float, position_count: int,
                    allow_existing: bool = False) -> tuple:
        """下单前检查。返回 (是否允许, 原因)。
        allow_existing=True 时豁免持仓数上限——用于对已有仓位的同向减仓/调仓，
        这类操作不增加品种数，不应受 MAX_POSITIONS 限制。"""
        if self.halted:
            return False, self.halt_reason
        if self.daily_orders >= self.config.max_daily_orders:
            return False, f"当日下单数已达上限 {self.config.max_daily_orders}"
        if not allow_existing and position_count >= self.config.max_positions:
            return False, f"持仓数已达上限 {self.config.max_positions}"

        # 单笔最大名义价值：亏损上限 × 权益 × 杠杆
        max_notional = self.config.max_single_loss_pct * equity * self.config.leverage
        if order_notional > max_notional:
            return False, (
                f"单笔名义价值 {order_notional:.2f} 超过上限 {max_notional:.2f} "
                f"(亏损上限{self.config.max_single_loss_pct*100:.1f}% × 权益 × {self.config.leverage}倍杠杆)"
            )
        return True, "通过"

    def record_order(self):
        self.daily_orders += 1
