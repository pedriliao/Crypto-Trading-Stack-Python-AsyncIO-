"""
Storage module: persists candlestick data and technical indicator results.

MVP goals:
- Default backend: append-write CSV
- Supports storing:
  1. Candlestick data (OHLCV)
  2. Technical indicator results (MA, RSI, MACD, signals, etc.)
- SQLite implementation reserved as a placeholder for future extension
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from .config import AppConfig

if TYPE_CHECKING:
    pass


class MarketDataStorage:
    """
    Market data storage class: responsible for persisting candle data and technical indicators.
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self._ensure_data_dir()

    def _ensure_data_dir(self) -> None:
        """Ensure the data directory exists."""
        if self.config.storage.backend == "csv":
            csv_path = Path(self.config.storage.csv_path)
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            indicators_path = Path(self.config.storage.indicators_csv_path)
            indicators_path.parent.mkdir(parents=True, exist_ok=True)
        elif self.config.storage.backend == "sqlite":
            sqlite_path = Path(self.config.storage.sqlite_path)
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    def save_ohlcv(self, ohlcv_df: pd.DataFrame, append: bool = True) -> None:
        """
        Save candlestick data to the storage backend.

        Parameters:
            ohlcv_df: DataFrame containing timestamp/open/high/low/close/volume columns.
            append: If True, append to existing file; if False, overwrite.
        """
        if ohlcv_df.empty:
            return

        if self.config.storage.backend == "csv":
            self._save_ohlcv_csv(ohlcv_df, append=append)
        elif self.config.storage.backend == "sqlite":
            self._save_ohlcv_sqlite(ohlcv_df, append=append)
        else:
            raise ValueError(f"Unknown storage backend: {self.config.storage.backend}")

    def save_indicators(self, indicators_df: pd.DataFrame, append: bool = True) -> None:
        """
        Save technical indicator results to the storage backend.

        Parameters:
            indicators_df: DataFrame containing indicator columns (close, ma_short, ma_long, rsi, macd, signal, etc.).
            append: If True, append to existing file; if False, overwrite.
        """
        if indicators_df.empty:
            return

        if self.config.storage.backend == "csv":
            self._save_indicators_csv(indicators_df, append=append)
        elif self.config.storage.backend == "sqlite":
            self._save_indicators_sqlite(indicators_df, append=append)
        else:
            raise ValueError(f"Unknown storage backend: {self.config.storage.backend}")

    def load_ohlcv(self) -> pd.DataFrame:
        """
        Load historical candlestick data.

        Returns:
            DataFrame of candle data; returns an empty DataFrame if the file does not exist.
        """
        if self.config.storage.backend == "csv":
            return self._load_ohlcv_csv()
        elif self.config.storage.backend == "sqlite":
            return self._load_ohlcv_sqlite()
        raise ValueError(f"Unknown storage backend: {self.config.storage.backend}")

    def load_indicators(self) -> pd.DataFrame:
        """
        Load historical technical indicator data.

        Returns:
            DataFrame of indicator data; returns an empty DataFrame if the file does not exist.
        """
        if self.config.storage.backend == "csv":
            return self._load_indicators_csv()
        elif self.config.storage.backend == "sqlite":
            return self._load_indicators_sqlite()
        raise ValueError(f"Unknown storage backend: {self.config.storage.backend}")

    # --- CSV implementation ---

    def _save_ohlcv_csv(self, df: pd.DataFrame, append: bool = True) -> None:
        """Save candlestick data to CSV."""
        path = Path(self.config.storage.csv_path)
        mode = "a" if append and path.exists() else "w"
        header = not (append and path.exists())
        df.to_csv(path, mode=mode, index=True, header=header)

    def _save_indicators_csv(self, df: pd.DataFrame, append: bool = True) -> None:
        """Save technical indicators to CSV."""
        path = Path(self.config.storage.indicators_csv_path)
        mode = "a" if append and path.exists() else "w"
        header = not (append and path.exists())
        df.to_csv(path, mode=mode, index=True, header=header)

    def _load_ohlcv_csv(self) -> pd.DataFrame:
        """Load candlestick data from CSV."""
        path = Path(self.config.storage.csv_path)
        if not path.exists():
            return pd.DataFrame(
                columns=["timestamp", "open", "high", "low", "close", "volume"]
            )
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        return df

    def _load_indicators_csv(self) -> pd.DataFrame:
        """Load technical indicator data from CSV."""
        path = Path(self.config.storage.indicators_csv_path)
        if not path.exists():
            return pd.DataFrame()
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        return df

    # --- SQLite placeholder implementation (not required for MVP) ---

    def _save_ohlcv_sqlite(self, df: pd.DataFrame, append: bool = True) -> None:
        """SQLite save candle data — placeholder."""
        # TODO: implement SQLite storage (not required for MVP)
        raise NotImplementedError("SQLite storage not yet implemented. Set backend to 'csv'.")

    def _save_indicators_sqlite(self, df: pd.DataFrame, append: bool = True) -> None:
        """SQLite save indicators — placeholder."""
        # TODO: implement SQLite storage (not required for MVP)
        raise NotImplementedError("SQLite storage not yet implemented. Set backend to 'csv'.")

    def _load_ohlcv_sqlite(self) -> pd.DataFrame:
        """SQLite load candle data — placeholder."""
        # TODO: implement SQLite read (not required for MVP)
        raise NotImplementedError("SQLite storage not yet implemented. Set backend to 'csv'.")

    def _load_indicators_sqlite(self) -> pd.DataFrame:
        """SQLite load indicators — placeholder."""
        # TODO: implement SQLite read (not required for MVP)
        raise NotImplementedError("SQLite storage not yet implemented. Set backend to 'csv'.")
