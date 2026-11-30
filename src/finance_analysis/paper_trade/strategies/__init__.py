"""Independently maintained Demo strategy implementations."""

from . import fa_core_multiscale, perpetual_drive

FA_CORE_TYPES = fa_core_multiscale.FA_CORE_TYPES
WINDOW_STRATEGIES = {perpetual_drive.TYPE: perpetual_drive.evaluate}
