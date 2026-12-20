"""OKX 模拟盘自动交易程序 - 命令行入口。

用法：
    python main.py check     # 检查连接与账户信息，不下单
    python main.py once      # 只跑一轮扫描
    python main.py run       # 持续运行（默认）
    python main.py closeall  # 紧急平掉所有持仓
"""
import argparse
import logging
import sys
from datetime import datetime

from config import Config
from engine import Engine


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("trader.log", encoding="utf-8"),
        ],
    )


# 版本标识：从任意一轮日志横幅即可一眼确认云端加载的是哪一版代码。
# 每次策略变更必须同步升级此常量，否则截图无法判断代码是否生效。
STRATEGY_VERSION = "v3.6"
MA120_EXIT_MODE = "触碰即平"  # v2.4: 最新K线最高/最低价触碰MA120即全平，不等收盘/实体
# v2.5: 加仓豁免持仓数上限(MAX_POSITIONS)，但加仓纳入全局风险预算——
#       每品种占用不得超其份额(权益×ma_global_risk_pct×权重)，三币种总风险≤权益×10%
# v2.6: 破MA20减半(MACUT20)冷却由3根提高到10根已收盘K线；每次实体收盘破位即可触发，
#       10根内重复破位不重复减；距上次减仓满10根后再次实体破位才触发下一次减半，可无限次。
# v2.7: 加仓规则改为"持仓中收盘再现同方向开仓信号即加仓现有量的1倍(仓位翻倍,0.1->0.2)"；
#       触发与开仓共用 _entry_bar 同一套判定；前提加仓后三币种总风险仍≤权益×10%；
#       修复 _manage 缺失 equity 参数导致的加仓 NameError 隐藏bug。
# v2.8: 风险预算由"4:3:3固定权重切分"改为"共享池先到先得"——
#       全局池=权益×10%三币种共用，单币种上限=权益×5%；谁先有信号谁先占用，
#       单币永不超过5%，剩余额度留给后续满足条件的其它币种，无信号则闲置观望。
# v2.9: 新增"大K线后反转减半仓"(MACUTBIG)——倒数第二根实体涨跌幅≥10%的大阳/大阴线，
#       最新一根已收盘K线出现衰竭反转(大阳后阴线/十字星、大阴后阳线/十字星)即减半；
#       优先级仅次于MA120全平，独立tag计数、默认2根冷却，可无限次重复。
# v3.0: 同向信号加仓(MAADD)改为回溯最近 ma_add_lookback(默认3)根已收盘K线，
#       任意一根出现同方向开仓信号即加仓，避免信号被后续小K线顶掉而错过。
# 2026-12-14: 开仓实体门槛 MA_BIG_BODY_PCT 由 1.0% 下调为 0.6%（仅新开仓生效，
#       加仓 MAADD 沿用 MA_ADD_BODY_PCT=1.0% 不变，且不校验影线）。
# v3.1 / 2026-12-15: 影线规则改为方向相关——顺势影线不限(做多下影/做空上影，越长越好)，
#       逆势影线(做多上影/做空下影)<=实体×MA_MAX_WICK_RATIO(20%)；
#       MA_MAX_WICK_RATIO 由 0.30→0.20，仅作用于新开仓，加仓仍不校验影线。
# v3.2 / 2026-12-16: 方向相关影线不变——做多下影/做空上影(顺势)越长越好不限，
#       逆势影线(做多上影/做空下影)<=实体×MA_MAX_WICK_RATIO(30%)——最多不超过实体的30%；
#       MA_MAX_WICK_RATIO 由 0.20→0.30，仅作用于新开仓，加仓仍不校验影线。
# v3.3 / 2026-12-16: 新增"触碰MA60减半仓"(MACUT60)——最新K线最高/最低价触碰最新MA60即减半，
#       不等收盘、不看盈亏（止盈止损都适用），优先级紧跟MA120全平；冷却 ma_cut60_cooldown(默认10根)，
#       可无限次重复；减半比例 ma_cut60_ratio(默认0.5)。tag=MACUT60 计入共用动作冷却。
# v3.4 / 2026-12-19: 开仓前置过滤（满足开仓信号后、下单前再确认，仅作用于新开仓）：
#       ①资金费率——做多时费率>=+0.01%不做多，做空时费率<=-0.01%不做空；取不到费率则放行；
#       ②止损空间——开仓价距全平线MA120绝对距离超过上限则不做(BTC>1500U/ETH>80U/SOL>1.5U)，
#         止损空间太大不做。加仓/持仓管理不变。
# v3.5 / 2026-12-19: 上述两道前置过滤扩展到【同向信号加仓(MAADD)】——加仓真正翻倍前同样确认：
#       做多加仓费率>=+0.01%不加、做空加仓费率<=-0.01%不加；加仓价距MA120超币种上限不加。
#       两道过滤抽成开仓/加仓共用方法 _entry_filters，口径完全一致；减仓/全平路径不受影响。
# v3.6 / 2026-12-20: 实体门槛由固定值(开仓0.6%/加仓1.0%)改为动态——开仓与加仓统一要求
#       当前K线实体涨跌幅绝对值 >= 最近 ma_body_avg_lookback(10) 根已收盘K线实体涨跌幅绝对值均值
#       × ma_body_avg_mult(2)；基准窗口不含信号K线本身。其余条件(排列/发散/放量/收盘五线/影线/两道过滤)不变。


def print_banner(config: Config):
    print("=" * 60)
    print("  OKX 模拟盘自动交易程序")
    print("  当前环境: 模拟盘 (SIMULATED) - 不涉及真实资金")
    print(f"  策略版本: {STRATEGY_VERSION} | 策略: {config.strategy} | 品种: {', '.join(config.symbols)}")
    print(f"  关键参数: 杠杆={config.leverage}x | MA120全平={MA120_EXIT_MODE} | "
          f"加仓倍数={config.ma_add_multiplier} | 带量=前{config.ma_vol_lookback}根均量x{config.ma_vol_mult}")
    print(f"  实体门槛(v3.6): 实体>=近{config.ma_body_avg_lookback}根均实体x{config.ma_body_avg_mult:g} "
          f"(开仓/加仓统一) | 逆势影线<={config.ma_max_wick_ratio*100:.0f}%实体")
    print(f"  开仓/加仓前置过滤: 资金费率±{config.ma_funding_rate_limit*100:.2f}% | "
          f"止损空间上限 MA120距离 BTC>{config.ma_stop_gap_max.get('BTC/USDT:USDT'):.0f}U "
          f"ETH>{config.ma_stop_gap_max.get('ETH/USDT:USDT'):.0f}U "
          f"SOL>{config.ma_stop_gap_max.get('SOL/USDT:USDT'):.1f}U")
    print(f"  时间: {datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 60)


def main():
    setup_logging()
    parser = argparse.ArgumentParser(description="OKX 模拟盘自动交易程序")
    parser.add_argument("mode", nargs="?", default="run",
                        choices=["run", "once", "check", "closeall"],
                        help="运行模式：run(默认)/once/check/closeall")
    args = parser.parse_args()

    config = Config()
    try:
        config.validate()
    except ValueError as e:
        print(f"[配置错误] {e}")
        sys.exit(1)

    print_banner(config)
    engine = Engine(config)

    if args.mode == "check":
        equity = engine.exchange.get_equity()
        positions = engine.exchange.get_all_positions()
        print(f"\n模拟盘账户权益: {equity:.2f} USDT")
        print(f"当前持仓: {positions if positions else '无'}")
        print(f"市场数量: {len(engine.exchange.ex.markets)}")
        print("\n连接正常。可运行 `python main.py once` 试跑一轮。")

    elif args.mode == "once":
        engine.run_once()

    elif args.mode == "closeall":
        engine.emergency_close_all()
        print("已尝试平掉所有持仓，请检查日志确认。")

    else:
        engine.run_forever()


if __name__ == "__main__":
    main()
