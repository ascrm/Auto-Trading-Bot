"""数据驱动的 AI 辅助防过拟合回测优化核心包（与实盘交易循环严格解耦）。"""

from binance_bot.optimizer.profiles import ProfileTamperedError, StrategyProfileStore
from binance_bot.optimizer.vault import (
    DatasetSplitSpec,
    DatasetSplitter,
    HoldoutVaultError,
    RiskInvariantGuard,
    VaultSealedMarketReader,
)

__all__ = [
    "DatasetSplitSpec",
    "DatasetSplitter",
    "HoldoutVaultError",
    "ProfileTamperedError",
    "RiskInvariantGuard",
    "StrategyProfileStore",
    "VaultSealedMarketReader",
]
