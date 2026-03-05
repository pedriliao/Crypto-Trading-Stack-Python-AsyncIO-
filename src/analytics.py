from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Any

import numpy as np
import pandas as pd

from .config import AppConfig, IndicatorConfig

# Do NOT import 'ta' at module level: on some macOS systems, ta's numpy dependency
# triggers a segfault via the Accelerate backend (see docs/SEGFAULT_FIX.md).
# Only import inside StrategyBacktester.compute_indicators_and_signals() so that
# code paths using only RiskEngine/Position never trigger the crash.


@dataclass
class Position:
    """
    Unified position abstraction.

    Fields:
    - symbol: trading pair, e.g. "BTC/USDT"
    - quantity: position size; >0 = long, <0 = short
    - instrument_type: spot / perpetual / option etc., for future risk model extensions
    - meta: additional info such as option strike price, expiry, etc.
    """

    symbol: str
    quantity: float
    instrument_type: str = "spot"
    meta: Optional[Dict[str, Any]] = None


def _compute_log_returns(price_df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute log-return matrix: log(P_t / P_{t-1}).

    Convention:
    - price_df index is datetime (ascending), columns are symbols
    - returned DataFrame has the same columns; first row is dropped (NaN)
    """
    return np.log(price_df / price_df.shift(1)).dropna(how="any")


class RiskEngine:
    """
    Core risk engine.

    Responsibilities:
    - Maintain in-memory state:
      - latest_prices: real-time price snapshot (from MarketStreamer / ticker)
      - positions: current holdings (from PositionManager or ccxt.fetch_balance)
      - volume_24h: 24h quote volume (for liquidity-adjusted Delta)
    - Using OHLCV query interface from TimescaleDB / StorageManager, compute:
      - Delta (raw and liquidity-adjusted)
      - Historical simulation VaR
      - Portfolio returns, Sharpe ratio
      - Max drawdown
      - Component VaR (per-asset VaR contribution)
    """

    def __init__(
        self,
        storage: Any,
        position_manager: Any | None = None,
        base_currency: str = "USDT",
    ) -> None:
        """
        Parameters:
        - storage: historical data access object; must implement
          fetch_ohlcv_dataframe(symbol, timeframe, limit)
        - position_manager: optional local position manager (needs get_positions())
        - base_currency: base currency for all risk calculations (USDT / USD etc.)
        """
        self.storage = storage
        self.position_manager = position_manager
        self.base_currency = base_currency

        # "BTC/USDT" -> latest price
        self.latest_prices: Dict[str, float] = {}
        # symbol -> Position
        self.positions: Dict[str, Position] = {}
        # symbol -> 24h quote volume (in base_currency), used for liquidity risk adjustment
        self.volume_24h: Dict[str, float] = {}

    # ------------------------------------------------------------------
    # Real-time state updates: price, liquidity, positions
    # ------------------------------------------------------------------

    def update_price(self, symbol: str, price: float) -> None:
        """
        Update the latest price for a trading pair.

        Typically called by MarketStreamer.watch_ticker when a new ticker arrives.
        """
        self.latest_prices[symbol] = float(price)

    def update_liquidity(self, symbol: str, volume_quote_24h: float) -> None:
        """
        Update 24h quote volume.

        Notes:
        - volume_quote_24h should use the exchange ticker's 24h quoteVolume
        - Units must match base_currency (e.g., both in USDT)
        """
        self.volume_24h[symbol] = float(volume_quote_24h)

    def update_positions_from_balance(self, balance: dict) -> None:
        """
        Parse positions from ccxt.fetch_balance() return value into self.positions.

        Example balance structure:
        balance = {
            "total": {
                "BTC": 0.1,
                "ETH": 2.0,
                "USDT": 500.0,
                ...
            },
            "free": {...},
            "used": {...},
            ...
        }
        """
        total = balance.get("total", {}) or {}
        positions: Dict[str, Position] = {}

        for asset, qty in total.items():
            qty_f = float(qty)
            # Filter out near-zero balances to avoid noise
            if abs(qty_f) < 1e-12:
                continue

            if asset == self.base_currency:
                # Base currency / stablecoin: treated as 1:1
                symbol = f"{asset}/{self.base_currency}"
                self.latest_prices.setdefault(symbol, 1.0)
            else:
                symbol = f"{asset}/{self.base_currency}"

            positions[symbol] = Position(
                symbol=symbol,
                quantity=qty_f,
                instrument_type="spot",
            )

        self.positions = positions

    def sync_positions_from_manager(self) -> None:
        """
        Sync positions from the injected position_manager.

        Convention:
        - position_manager.get_positions() -> Dict[str, Position]
        """
        if not self.position_manager:
            return
        positions = self.position_manager.get_positions()
        if isinstance(positions, dict):
            self.positions = positions

    def sync_from_ledger(self, ledger: Any) -> None:
        """
        Sync positions from VirtualLedger (shadow accounting) into RiskEngine.

        Purpose:
        - In paper trading / sandbox mode, call this immediately after a virtual
          fill to translate ledger.balances into self.positions, so that
          get_total_delta(), VaR, and Delta calculations reflect the virtual
          account. Switching to live trading only requires changing the data source.
        - Constructs Position(symbol=f"{asset}/{base_currency}", quantity=qty) for
          each multi-asset balance; base currency (e.g., USDT) maps to a
          "stablecoin" position priced at 1.0.

        Parameters:
            ledger: VirtualLedger instance with balances: Dict[str, float].
        """
        positions: Dict[str, Position] = {}
        for asset, qty in ledger.balances.items():
            if abs(qty) < 1e-12:
                continue
            if asset == self.base_currency:
                symbol = f"{asset}/{self.base_currency}"
                self.latest_prices.setdefault(symbol, 1.0)
            else:
                symbol = f"{asset}/{self.base_currency}"
            positions[symbol] = Position(symbol=symbol, quantity=float(qty), instrument_type="spot")
        self.positions = positions

    # ------------------------------------------------------------------
    # Delta: raw Delta + liquidity-adjusted Delta
    # ------------------------------------------------------------------

    def get_positions_df(
        self,
        *,
        use_liquidity_adjustment: bool = True,
        liq_threshold: float = 0.05,
        liq_alpha: float = 2.0,
    ) -> pd.DataFrame:
        """
        Vectorize current positions and their risk metrics into a DataFrame.

        Column descriptions:
        - quantity: position size
        - price: latest price
        - delta_base: raw Delta (in base_currency)
        - notional: |delta_base|, nominal exposure
        - volume_24h: 24-hour quote volume for the symbol
        - liq_ratio: notional / volume_24h, position as fraction of 24h volume
        - liquidity_factor: liquidity penalty factor
        - delta_liq_adjusted: liquidity-adjusted Delta

        Parameters:
        - use_liquidity_adjustment: whether to apply liquidity penalty
        - liq_threshold: safe threshold as fraction of 24h volume (e.g., 0.05 = 5%)
        - liq_alpha: penalty intensity coefficient
        """
        if not self.positions:
            return pd.DataFrame(
                columns=[
                    "symbol",
                    "quantity",
                    "price",
                    "delta_base",
                    "notional",
                    "volume_24h",
                    "liq_ratio",
                    "liquidity_factor",
                    "delta_liq_adjusted",
                ]
            ).set_index("symbol")

        rows: list[dict[str, float | str]] = []
        for symbol, pos in self.positions.items():
            price = self.latest_prices.get(symbol)
            vol_24h = self.volume_24h.get(symbol)

            rows.append(
                {
                    "symbol": symbol,
                    "quantity": float(pos.quantity),
                    "price": float(price) if price is not None else np.nan,
                    "volume_24h": float(vol_24h) if vol_24h is not None else np.nan,
                }
            )

        df = pd.DataFrame(rows).set_index("symbol")
        df["price"] = df["price"].fillna(0.0)

        # Raw Delta and nominal exposure
        df["delta_base"] = df["quantity"] * df["price"]
        df["notional"] = df["delta_base"].abs()

        # Liquidity info: missing volume_24h is treated as infinity (ratio ~ 0, no penalty)
        df["volume_24h"] = df["volume_24h"].fillna(np.inf)
        df["liq_ratio"] = df["notional"] / df["volume_24h"]
        df["liq_ratio"] = df["liq_ratio"].replace([np.inf, -np.inf], 0.0)

        if use_liquidity_adjustment:
            # Linear penalty for the portion exceeding the threshold
            excess = (df["liq_ratio"] - liq_threshold).clip(lower=0.0)
            df["liquidity_factor"] = 1.0 + liq_alpha * excess
        else:
            df["liquidity_factor"] = 1.0

        df["delta_liq_adjusted"] = df["delta_base"] * df["liquidity_factor"]
        return df

    def get_total_delta(self, *, liquidity_adjusted: bool = True) -> float:
        """
        Compute total portfolio Delta.

        Parameters:
        - liquidity_adjusted: whether to use liquidity-adjusted Delta for aggregation
        """
        df = self.get_positions_df(use_liquidity_adjustment=liquidity_adjusted)
        if df.empty:
            return 0.0
        col = "delta_liq_adjusted" if liquidity_adjusted else "delta_base"
        return float(df[col].sum())

    # ------------------------------------------------------------------
    # Historical data fetch and portfolio return construction
    # ------------------------------------------------------------------

    async def _fetch_daily_close_df(
        self,
        symbols: list[str],
        window: int = 90,
        timeframe: str = "1d",
    ) -> pd.DataFrame:
        """
        Fetch the most recent window+1 daily close prices for the given symbols
        from storage.

        Returns:
        - index: datetime (UTC ascending)
        - columns: close price for each symbol
        """
        if not self.storage:
            return pd.DataFrame()

        dfs: list[pd.Series] = []
        for sym in symbols:
            df_sym = await self.storage.fetch_ohlcv_dataframe(
                symbol=sym,
                timeframe=timeframe,
                limit=window + 1,
            )
            if df_sym is None or df_sym.empty:
                continue
            # Keep only the close column, renamed to the symbol
            dfs.append(df_sym["close"].rename(sym))

        if not dfs:
            return pd.DataFrame()

        price_df = pd.concat(dfs, axis=1).dropna(how="any")
        return price_df.sort_index()

    def _get_current_delta_vector(self, symbols: list[str]) -> np.ndarray:
        """
        Build a nominal Delta vector (in base_currency) from current positions and prices.
        """
        deltas: list[float] = []
        for sym in symbols:
            pos = self.positions.get(sym)
            price = self.latest_prices.get(sym, 0.0)
            qty = pos.quantity if pos else 0.0
            deltas.append(qty * price)
        return np.asarray(deltas, dtype=float)

    def _compute_portfolio_returns(
        self,
        returns_df: pd.DataFrame,
        symbols: list[str],
    ) -> pd.Series:
        """
        Compute portfolio relative return series from multi-asset return matrix
        and current Delta vector.

        Definition:
        - Portfolio PnL_t = sum_i Δ_i * r_{i,t}
        - Portfolio return r_p,t = PnL_t / sum_i |Δ_i|
        """
        if returns_df.empty:
            return pd.Series(dtype=float)

        returns_df = returns_df[symbols]
        delta_vec = self._get_current_delta_vector(symbols)
        total_exposure = float(np.sum(np.abs(delta_vec)))
        if total_exposure <= 0:
            return pd.Series(dtype=float)

        R = returns_df.to_numpy()  # (T, N)
        pnl = R @ delta_vec  # (T,)
        portfolio_returns = pnl / total_exposure
        return pd.Series(
            data=portfolio_returns,
            index=returns_df.index,
            name="portfolio_return",
        )

    # ------------------------------------------------------------------
    # Historical simulation VaR + Component VaR
    # ------------------------------------------------------------------

    async def calculate_historical_var(
        self,
        confidence: float = 0.95,
        window: int = 90,
        timeframe: str = "1d",
    ) -> Optional[float]:
        """
        Historical simulation VaR (in base_currency).

        Returns:
        - VaR value (typically negative, representing maximum possible loss
          at the given confidence level)
        - None if insufficient data
        """
        if not self.positions:
            return 0.0

        symbols = list(self.positions.keys())
        price_df = await self._fetch_daily_close_df(
            symbols=symbols,
            window=window,
            timeframe=timeframe,
        )
        if price_df.empty or price_df.shape[0] < 2:
            return None

        returns_df = _compute_log_returns(price_df)
        returns_df = returns_df[symbols]

        delta_vec = self._get_current_delta_vector(symbols)
        if np.allclose(delta_vec, 0.0):
            return 0.0

        R = returns_df.to_numpy()
        pnl_array = R @ delta_vec  # Historical daily PnL series

        var_percentile = 100 * (1.0 - confidence)
        var_value = float(np.percentile(pnl_array, var_percentile))
        return var_value

    def _compute_component_var(
        self,
        returns_df: pd.DataFrame,
        symbols: list[str],
        delta_vec: np.ndarray,
        total_pnl: np.ndarray,
        total_var: float,
    ) -> pd.DataFrame:
        """
        Compute Component VaR (per-asset VaR contribution) from historical
        simulation results.

        Returns:
        - DataFrame indexed by symbol, with columns:
          - std_pnl: historical PnL standard deviation for this asset
          - corr_with_total: correlation with total portfolio PnL
          - weight: contribution weight
          - component_var: VaR allocated to this asset
        """
        if returns_df.empty:
            return pd.DataFrame()

        R = returns_df[symbols].to_numpy()  # (T, N)
        asset_pnl = R * delta_vec.reshape(1, -1)

        total_pnl_arr = np.asarray(total_pnl).reshape(-1)
        T, N = asset_pnl.shape

        stds: list[float] = []
        corrs: list[float] = []
        total_std = float(total_pnl_arr.std(ddof=1)) if T > 1 else 0.0

        for i in range(N):
            pnl_i = asset_pnl[:, i]
            std_i = float(pnl_i.std(ddof=1)) if T > 1 else 0.0
            stds.append(std_i)

            if std_i == 0.0 or total_std == 0.0:
                corr_i = 0.0
            else:
                corr_i = float(np.corrcoef(pnl_i, total_pnl_arr)[0, 1])
            corrs.append(corr_i)

        stds_arr = np.asarray(stds)
        corrs_arr = np.asarray(corrs)
        raw = stds_arr * corrs_arr

        if np.allclose(raw, 0.0):
            weights = np.zeros_like(raw)
        else:
            weights = raw / raw.sum()

        component_vars = weights * float(total_var)

        return pd.DataFrame(
            {
                "symbol": symbols,
                "std_pnl": stds_arr,
                "corr_with_total": corrs_arr,
                "weight": weights,
                "component_var": component_vars,
            }
        ).set_index("symbol").sort_values("component_var")

    async def calculate_var_with_components(
        self,
        confidence: float = 0.95,
        window: int = 90,
        timeframe: str = "1d",
    ) -> dict[str, Any] | None:
        """
        Return both portfolio VaR and per-asset VaR contribution table.

        Return dict:
        {
            "total_var": float,
            "components": pd.DataFrame
        }
        """
        if not self.positions:
            return {"total_var": 0.0, "components": pd.DataFrame()}

        symbols = list(self.positions.keys())
        price_df = await self._fetch_daily_close_df(
            symbols=symbols,
            window=window,
            timeframe=timeframe,
        )
        if price_df.empty or price_df.shape[0] < 2:
            return None

        returns_df = _compute_log_returns(price_df)
        returns_df = returns_df[symbols]

        delta_vec = self._get_current_delta_vector(symbols)
        if np.allclose(delta_vec, 0.0):
            return {"total_var": 0.0, "components": pd.DataFrame()}

        R = returns_df.to_numpy()
        pnl_array = R @ delta_vec

        var_percentile = 100 * (1.0 - confidence)
        var_value = float(np.percentile(pnl_array, var_percentile))

        components = self._compute_component_var(
            returns_df=returns_df,
            symbols=symbols,
            delta_vec=delta_vec,
            total_pnl=pnl_array,
            total_var=var_value,
        )
        return {"total_var": var_value, "components": components}

    # ------------------------------------------------------------------
    # Sharpe ratio and maximum drawdown
    # ------------------------------------------------------------------

    @staticmethod
    def _annual_factor(freq: str = "D") -> float:
        """
        Return the annualization scaling factor for the given sampling frequency.

        - Daily: "D" -> sqrt(252)
        - Hourly: "H" -> sqrt(24 * 365)
        """
        if freq == "D":
            return float(np.sqrt(252))
        if freq == "H":
            return float(np.sqrt(24 * 365))
        return 1.0

    def calculate_sharpe(
        self,
        returns: pd.Series,
        risk_free_rate: float = 0.0,
        freq: str = "D",
    ) -> Optional[float]:
        """
        Compute annualized Sharpe ratio from a portfolio return series.

        Parameters:
        - returns: portfolio return series (simple or log returns)
        - risk_free_rate: risk-free rate at the same frequency (typically 0 in crypto)
        - freq: "D" / "H" etc., used to determine the annualization factor
        """
        if returns is None or returns.empty:
            return None

        excess = returns - risk_free_rate
        mean = float(excess.mean())
        std = float(excess.std(ddof=1))

        if std == 0.0 or np.isnan(std):
            return None

        sharpe = mean / std
        return float(sharpe * self._annual_factor(freq=freq))

    def calculate_max_drawdown(
        self,
        returns: pd.Series,
        initial_equity: float = 1.0,
        *,
        as_log_returns: bool = False,
    ) -> Optional[float]:
        """
        Compute maximum drawdown from a return series.

        Parameters:
        - returns: return series; set as_log_returns=True for log returns.
        - initial_equity: starting equity.
        - as_log_returns: if True, compute equity as
          initial_equity * exp(cumsum(returns)) to avoid the error of applying
          (1+r).cumprod() to log returns.

        Returns:
        - Maximum drawdown (negative), e.g. -0.35 means -35%
        """
        if returns is None or returns.empty:
            return None

        if as_log_returns:
            # Log returns: equity = initial * exp(cumulative log returns),
            # avoids the distortion of (1+r).cumprod() on log returns
            equity = initial_equity * np.exp(returns.cumsum())
        else:
            equity = initial_equity * (1.0 + returns).cumprod()
        running_max = equity.cummax()
        # Guard against division by zero: treat running_max == 0 as -100% drawdown
        drawdown = (equity - running_max) / running_max
        drawdown = drawdown.where(running_max > 0, -1.0)
        max_dd = float(drawdown.min())
        return max_dd


# ---------------------------------------------------------------------------
# Strategy Backtester (Module B): shares numpy/pandas dependencies with RiskEngine
# ---------------------------------------------------------------------------

class StrategyBacktester:
    """
    Strategy backtester: computes technical indicators, generates signals, and
    runs P&L backtests on candlestick data.

    Core functions:
    1. Compute technical indicators (SMA, RSI)
    2. Generate trading signals (SMA crossover strategy)
    3. Compute strategy backtest P&L curve
    """

    def __init__(self, config: AppConfig):
        """
        Initialize the strategy backtester.

        Parameters:
        - config: application configuration object containing indicator parameters
        """
        self.config = config
        self.indicator_config: IndicatorConfig = config.indicators

        # SMA strategy parameters from config (classic SMA crossover uses 20/50)
        self.fast_window = self.indicator_config.sma_fast  # fast period, default 20
        self.slow_window = self.indicator_config.sma_slow  # slow period, default 50
        self.rsi_window = self.indicator_config.rsi_period  # RSI period, default 14

    def compute_indicators_and_signals(self, ohlcv_df: pd.DataFrame) -> pd.DataFrame:
        """
        Steps 1 and 2: compute technical indicators and generate trading signals.

        Parameters:
        - ohlcv_df: OHLCV DataFrame with columns: open, high, low, close, volume;
            index should be datetime.

        Returns:
        - DataFrame: original OHLCV data + indicators + trading signals
            New columns:
            - SMA_Fast: fast moving average
            - SMA_Slow: slow moving average
            - RSI: Relative Strength Index
            - Signal: trading signal (1=long, -1=short, 0=no signal)
            - Strategy_Position: strategy position change (1=buy, -1=sell, 0=hold)
        """
        if ohlcv_df.empty:
            return ohlcv_df

        # Work on a copy to avoid modifying the original data
        df = ohlcv_df.copy()

        # ============================================================
        # Step 1.1: Compute Simple Moving Averages (SMA)
        # ============================================================
        print(f"[Strategy] Computing SMA: fast={self.fast_window} periods, slow={self.slow_window} periods")
        df["SMA_Fast"] = df["close"].rolling(window=self.fast_window).mean()
        df["SMA_Slow"] = df["close"].rolling(window=self.slow_window).mean()

        # Note: the first (slow_window-1) rows will be NaN due to insufficient window data — this is expected

        # ============================================================
        # Step 1.2: Compute Relative Strength Index (RSI)
        # ============================================================
        print(f"[Strategy] Computing RSI: period={self.rsi_window}")
        try:
            # Lazy import of 'ta' to avoid triggering numpy/Accelerate segfault
            # in code paths that only use RiskEngine
            from ta.momentum import RSIIndicator
            rsi_indicator = RSIIndicator(close=df["close"], window=self.rsi_window)
            df["RSI"] = rsi_indicator.rsi()
        except Exception as e:
            print(f"[Strategy] Warning: ta library RSI failed, using fallback: {e}")
            # Fallback: pure pandas RSI implementation, no ta dependency
            df["RSI"] = self._compute_rsi_manual(df["close"], self.rsi_window)

        # ============================================================
        # Step 2: Generate trading signals (SMA crossover strategy)
        # ============================================================
        print("[Strategy] Generating trading signals (SMA crossover)")

        # 2.1 Initialize Signal column to 0
        df["Signal"] = 0

        # 2.2 Generate signals (vectorized)
        # Fast > Slow → 1 (potential long signal)
        df.loc[df["SMA_Fast"] > df["SMA_Slow"], "Signal"] = 1
        # Fast < Slow → -1 (potential short / exit signal)
        df.loc[df["SMA_Fast"] < df["SMA_Slow"], "Signal"] = -1

        # 2.3 Identify actual trade entries/exits
        # Use diff() to find where the signal changes
        # 1: buy / reverse to long; -1: sell / reverse to short; 0: no change
        df["Strategy_Position"] = df["Signal"].diff()

        # Drop NaN rows introduced by rolling windows
        # Note: dropna() removes the first slow_window rows (SMA warm-up); this is expected
        initial_rows = len(df)
        df.dropna(inplace=True)
        dropped_rows = initial_rows - len(df)
        if dropped_rows > 0:
            print(f"[Strategy] Dropped {dropped_rows} rows (SMA/RSI rolling window warm-up — expected)")

        return df

    def compute_backtest_pnl(self, df_with_signals: pd.DataFrame) -> pd.DataFrame:
        """
        Step 3: strategy backtest and P&L performance calculation.

        Uses log-return method to compute the cumulative P&L curve.

        Parameters:
        - df_with_signals: DataFrame containing Signal column (from
          compute_indicators_and_signals)

        Returns:
        - DataFrame: original data + P&L columns
            New columns:
            - Log_Returns: log return per bar
            - Strategy_Returns: strategy return (based on previous bar's signal)
            - Cumulative_PnL: cumulative strategy P&L curve (wealth index, starts at 1.0)
            - Benchmark_PnL: buy-and-hold benchmark P&L curve
        """
        if df_with_signals.empty or "Signal" not in df_with_signals.columns:
            print("[Strategy] Warning: input data is empty or missing Signal column")
            return df_with_signals

        print("[Strategy] Computing strategy backtest P&L")

        df = df_with_signals.copy()

        # ============================================================
        # Step 3.1: Compute log returns per bar
        # ============================================================
        # Log return: log(Pt / P(t-1)), standard in financial time-series analysis
        df["Log_Returns"] = np.log(df["close"] / df["close"].shift(1))

        # ============================================================
        # Step 3.2: Compute strategy P&L
        # ============================================================
        # Strategy return = previous bar's signal × current bar's log return
        # shift(1) ensures we use the *previous bar's* signal to trade the
        # *current bar's* price change:
        # - If previous bar was long (Signal = 1), return moves with price
        # - If previous bar was short (Signal = -1), return moves against price
        df["Strategy_Returns"] = df["Signal"].shift(1) * df["Log_Returns"]

        # ============================================================
        # Step 3.3: Compute cumulative P&L curve
        # ============================================================
        # cumsum() accumulates log returns; np.exp() converts to wealth index
        # Initial capital assumed to be 1.0; final value is the multiple of initial
        df["Cumulative_PnL"] = np.exp(df["Strategy_Returns"].cumsum())

        # Buy-and-hold benchmark P&L for comparison
        df["Benchmark_PnL"] = np.exp(df["Log_Returns"].cumsum())

        # Drop NaN in the first row (caused by shift(1))
        df.dropna(subset=["Strategy_Returns"], inplace=True)

        # Compute final performance metrics
        final_strategy_pnl = df["Cumulative_PnL"].iloc[-1] if len(df) > 0 else 1.0
        final_benchmark_pnl = df["Benchmark_PnL"].iloc[-1] if len(df) > 0 else 1.0
        total_return = (final_strategy_pnl - 1.0) * 100
        benchmark_return = (final_benchmark_pnl - 1.0) * 100

        print(f"[Strategy] Backtest complete!")
        print(f"  Strategy total return: {total_return:.2f}%")
        print(f"  Benchmark total return: {benchmark_return:.2f}%")
        print(f"  Excess return: {total_return - benchmark_return:.2f}%")

        return df

    def run_full_backtest(self, ohlcv_df: pd.DataFrame) -> pd.DataFrame:
        """
        Run the full backtest pipeline: indicator computation + signal generation
        + P&L calculation.

        This is the most convenient method; completes all steps in one call.

        Parameters:
        - ohlcv_df: OHLCV DataFrame

        Returns:
        - DataFrame: complete data with all indicators, signals, and P&L
        """
        print("\n" + "=" * 60)
        print("Starting strategy backtest")
        print("=" * 60)

        # Steps 1 and 2: compute indicators and signals
        df_with_signals = self.compute_indicators_and_signals(ohlcv_df)

        if df_with_signals.empty:
            print("[Strategy] Error: data is empty after indicator computation")
            return pd.DataFrame()

        # Step 3: compute P&L
        df_with_pnl = self.compute_backtest_pnl(df_with_signals)

        print("=" * 60)
        print("Strategy backtest complete")
        print("=" * 60 + "\n")

        return df_with_pnl

    def _compute_rsi_manual(self, prices: pd.Series, period: int = 14) -> pd.Series:
        """
        Manually compute RSI (fallback when ta library is unavailable).

        Parameters:
        - prices: price series (typically close prices)
        - period: computation period, default 14

        Returns:
        - Series: RSI values
        """
        delta = prices.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()

        rs = gain / loss
        rsi = 100 - (100 / (1 + rs))
        return rsi
