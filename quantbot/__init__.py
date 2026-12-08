"""quantbot - a paper-first, risk-managed long/short trading bot.

Design goals (in this order): do not lose money by accident, be testable offline,
behave identically in backtest and live (same ``decide()`` code path), be honest
about what has and has not been validated.
"""

__version__ = "0.1.0"
