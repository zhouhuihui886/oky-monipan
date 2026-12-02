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


def print_banner(config: Config):
    print("=" * 60)
    print("  OKX 模拟盘自动交易程序")
    print("  当前环境: 模拟盘 (SIMULATED) - 不涉及真实资金")
    print(f"  策略: {config.strategy} | 品种: {', '.join(config.symbols)}")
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
