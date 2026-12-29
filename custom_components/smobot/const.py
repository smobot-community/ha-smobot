"""Constants for the Smobot integration."""

from logging import Logger, getLogger

LOGGER: Logger = getLogger(__package__)

DOMAIN = "smobot"

MANUFACTURER = "IOT Controls (unofficial integration)"
MODEL = "Smobot"

CONF_POLL_INTERVAL = "poll_interval"
CONF_OFFLINE_WINDOW = "offline_window"

DEFAULT_POLL_INTERVAL = 15  # seconds
MIN_POLL_INTERVAL = 5
MAX_POLL_INTERVAL = 60

DEFAULT_OFFLINE_WINDOW = 90  # seconds, per notes/api.md's connection-reset behaviour

# The only write this integration ever sends is a clamped set point - CLAUDE.md rule 2.
MIN_SETPOINT_F = 150
MAX_SETPOINT_F = 600
SETPOINT_STEP_F = 5

# How long to poll for read-back confirmation after a set point write.
SETPOINT_CONFIRM_TIMEOUT = 10  # seconds

# Bounded history of raw payloads kept for diagnostics downloads.
DIAGNOSTICS_RAW_HISTORY = 20
