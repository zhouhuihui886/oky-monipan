"""交易引擎：拉取数据 -> 计算信号 -> 风控校验 -> 调仓 -> 等待下一轮。"""
import logging
import time
from datetime import datetime

import ccxt

from config import Config
from exchange import OkxExchange
from risk import RiskManager
from strategies import build_strategy

logger = logging.getLogger(__name__)

# 调仓容差：目标与当前持仓差异小于该比例时不动作，避免频繁微小下单
REBALANCE_TOL = 0.10


class Engine:
    def __init__(self, config: Config):
        self.config = config
        self.exchange = OkxExchange(config)
        self.strategy = build_strategy(config.strategy, config, self.exchange)
        self.risk = RiskManager(config)
        self.running = True

    def stop(self):
        self.running = False

    def _rebalance(self, symbol: str, signal, equity: float, price: float):
        """把当前仓位调整到策略目标仓位。"""
        if signal.side == "hold":
            logger.info(f"{symbol} 保持不动 | {signal.reason}")
            return

        current = self.exchange.get_position(symbol)
        cur_side, cur_amount = current["side"], current["amount"]

        # 平仓
        if signal.side == "flat":
            if cur_side != "flat":
                order = (self.exchange.close_long(symbol, cur_amount, tag=signal.tag) if cur_side == "long"
                         else self.exchange.close_short(symbol, cur_amount, tag=signal.tag))
                if order:
                    self.risk.record_order()
            return

        # 同向调仓：目标 > 当前 -> 加仓差额；目标 < 当前 -> 平掉差额
        if cur_side == signal.side:
            diff = signal.amount - cur_amount
            if abs(diff) <= cur_amount * REBALANCE_TOL:
                logger.info(f"{symbol} 仓位接近目标，跳过调仓 | {signal.reason}")
                return
            order_notional = abs(diff) * price
            # 同向调仓(加仓diff>0/减仓diff<0)都不增加品种数，豁免 MAX_POSITIONS 持仓数上限；
            # 其余风控(单笔金额/熔断/下单数)照常校验。加仓的"三币种总风险≤权益×10%"
            # 由策略层 _manage 的全局风险预算闸门负责(ma_global_risk_pct)。
            ok, why = self.risk.allow_order(
                equity, order_notional, len(self.exchange.get_all_positions()),
                allow_existing=True,
            )
            if not ok:
                logger.warning(f"{symbol} 调仓被风控拦截: {why}")
                return
            if diff > 0:
                order = (self.exchange.open_long(symbol, abs(diff), tag=signal.tag) if signal.side == "long"
                         else self.exchange.open_short(symbol, abs(diff), tag=signal.tag))
            else:
                order = (self.exchange.close_long(symbol, abs(diff), tag=signal.tag) if signal.side == "long"
                         else self.exchange.close_short(symbol, abs(diff), tag=signal.tag))
            if order:
                self.risk.record_order()
            return

        # 反向：先平旧仓，再开新仓
        if cur_side != "flat":
            close_order = (self.exchange.close_long(symbol, cur_amount, tag=signal.tag) if cur_side == "long"
                           else self.exchange.close_short(symbol, cur_amount, tag=signal.tag))
            if close_order:
                self.risk.record_order()
            time.sleep(1)

        order_notional = signal.amount * price
        ok, why = self.risk.allow_order(equity, order_notional, len(self.exchange.get_all_positions()))
        if not ok:
            logger.warning(f"{symbol} 开仓被风控拦截: {why}")
            return
        order = (self.exchange.open_long(symbol, signal.amount, tag=signal.tag) if signal.side == "long"
                 else self.exchange.open_short(symbol, signal.amount, tag=signal.tag))
        if order:
            self.risk.record_order()

    def run_once(self):
        """执行一轮扫描。"""
        equity = self.exchange.get_equity()
        self.risk.check_equity(equity)

        if self.risk.halted:
            logger.warning("风控熔断中，仅监控不交易")
            return

        for symbol in self.config.symbols:
            if not self.running:
                break
            try:
                ohlcv = self.exchange.fetch_ohlcv(symbol, self.config.timeframe, self.config.ohlcv_limit)
                price = float(ohlcv[-1][4])
                position = self.exchange.get_position(symbol)
                signal = self.strategy.compute_signal(symbol, ohlcv, position, equity)
                logger.info(
                    f"[{datetime.now():%H:%M:%S}] {symbol} 现价={price:.4f} "
                    f"持仓={position['side']}/{position['amount']:.4f} "
                    f"信号={signal.side} | {signal.reason}"
                )
                self._rebalance(symbol, signal, equity, price)
            except ccxt.BaseError as e:
                logger.error(f"{symbol} 交易所错误: {e}")
            except Exception as e:
                logger.exception(f"{symbol} 未预期错误: {e}")

    def run_forever(self):
        logger.info(
            f"启动自动交易 | 模拟盘 | 策略={self.config.strategy} | "
            f"品种={','.join(self.config.symbols)} | 周期={self.config.timeframe} | "
            f"轮询={self.config.loop_interval}秒"
        )
        try:
            while self.running:
                self.run_once()
                for _ in range(self.config.loop_interval):
                    if not self.running:
                        break
                    time.sleep(1)
        except KeyboardInterrupt:
            logger.info("收到中断信号，准备退出")
        finally:
            self.stop()

    def emergency_close_all(self):
        """紧急平掉所有持仓（模拟盘演练用）。"""
        for symbol in self.config.symbols:
            try:
                self.exchange.close_all(symbol)
            except Exception as e:
                logger.error(f"{symbol} 紧急平仓失败: {e}")
