"""Constants for Vacuum Assistant."""

from __future__ import annotations

DOMAIN = "vacuum_assistant"
VERSION = "0.1.0"

STORAGE_VERSION = 1
STORAGE_KEY_DATA = f"{DOMAIN}.data"
STORAGE_KEY_HISTORY = f"{DOMAIN}.history"

URL_BASE = "/vacuum_assistant_static"
FRONTEND_FILE = "vacuum-assistant.js"
PANEL_URL_PATH = "vacuum-assistant"
PANEL_COMPONENT = "vacuum-assistant-panel"

# Cleaning modes (Valetudo OperationModeControlCapability preset names)
MODE_VACUUM = "vacuum"
MODE_MOP = "mop"
MODE_VACUUM_AND_MOP = "vacuum_and_mop"
MODE_VACUUM_THEN_MOP = "vacuum_then_mop"
MODES = [MODE_VACUUM, MODE_MOP, MODE_VACUUM_AND_MOP, MODE_VACUUM_THEN_MOP]

# When a robot doesn't support the requested mode, try these in order.
MODE_FALLBACKS: dict[str, list[str]] = {
    MODE_VACUUM: [MODE_VACUUM, MODE_VACUUM_AND_MOP, MODE_VACUUM_THEN_MOP],
    MODE_MOP: [MODE_MOP, MODE_VACUUM_AND_MOP, MODE_VACUUM_THEN_MOP, MODE_VACUUM],
    MODE_VACUUM_AND_MOP: [MODE_VACUUM_AND_MOP, MODE_VACUUM_THEN_MOP, MODE_MOP, MODE_VACUUM],
    MODE_VACUUM_THEN_MOP: [MODE_VACUUM_THEN_MOP, MODE_VACUUM_AND_MOP, MODE_MOP, MODE_VACUUM],
}

# Prediction priors: seconds per m2 per pass, before any history exists.
DEFAULT_RATE_S_PER_M2 = {
    MODE_VACUUM: 50.0,
    MODE_MOP: 60.0,
    MODE_VACUUM_AND_MOP: 60.0,
    MODE_VACUUM_THEN_MOP: 110.0,
}
DEFAULT_ROOM_SECONDS = 600.0
DEFAULT_OVERHEAD_SECONDS = 120.0
DEFAULT_PASS_FACTOR = 0.95  # each extra pass costs ~95% of the first one

# Job tracking
DEFAULT_COMPLETION_GRACE = 120  # seconds docked/idle before a job counts as finished
DEFAULT_MAP_REFRESH = 2  # seconds between live map refreshes in the card popup
MIN_MAP_REFRESH = 1
MAX_MAP_REFRESH = 60
START_TIMEOUT = 180  # seconds to wait for the robot to start cleaning
POLL_INTERVAL = 15  # seconds, while jobs are running
REFRESH_INTERVAL = 600  # seconds, robot metadata (segments, modes)
MIN_AREA_RATIO_FOR_VALID = 0.4  # cleaned area / expected area to accept a run

# Home Assistant vacuum states
STATE_CLEANING = "cleaning"
STATE_RETURNING = "returning"
STATE_PAUSED = "paused"
STATE_ERROR = "error"
STATE_DOCKED = "docked"
STATE_IDLE = "idle"

ROOM_ICON_PRESETS = [
    {"icon": "mdi:sofa", "label": "Living room"},
    {"icon": "mdi:silverware-fork-knife", "label": "Kitchen"},
    {"icon": "mdi:table-chair", "label": "Dining room"},
    {"icon": "mdi:bed-king", "label": "Bedroom"},
    {"icon": "mdi:bed-single", "label": "Guest room"},
    {"icon": "mdi:teddy-bear", "label": "Kids room"},
    {"icon": "mdi:shower", "label": "Bathroom"},
    {"icon": "mdi:toilet", "label": "Toilet"},
    {"icon": "mdi:desk", "label": "Office"},
    {"icon": "mdi:door", "label": "Entrance"},
    {"icon": "mdi:shoe-print", "label": "Hallway"},
    {"icon": "mdi:stairs", "label": "Stairs"},
    {"icon": "mdi:washing-machine", "label": "Laundry"},
    {"icon": "mdi:hanger", "label": "Dressing"},
    {"icon": "mdi:garage", "label": "Garage"},
    {"icon": "mdi:dumbbell", "label": "Gym"},
    {"icon": "mdi:television", "label": "TV room"},
    {"icon": "mdi:floor-plan", "label": "Other"},
]

# keyword -> icon, used to guess an icon from a room name
ICON_KEYWORDS = [
    (("living", "salon", "lounge", "séjour", "sejour"), "mdi:sofa"),
    (("kitchen", "cuisine"), "mdi:silverware-fork-knife"),
    (("dining", "salle à manger", "salle a manger"), "mdi:table-chair"),
    (("kid", "child", "enfant", "nursery", "baby"), "mdi:teddy-bear"),
    (("guest", "amis"), "mdi:bed-single"),
    (("bed", "chambre", "master"), "mdi:bed-king"),
    (("bath", "shower", "douche", "salle de bain", "sdb"), "mdi:shower"),
    (("toilet", "wc", "restroom"), "mdi:toilet"),
    (("office", "study", "bureau"), "mdi:desk"),
    (("entr", "foyer"), "mdi:door"),
    (("hall", "corridor", "couloir", "couloir"), "mdi:shoe-print"),
    (("stair", "escalier"), "mdi:stairs"),
    (("laundry", "buanderie", "utility"), "mdi:washing-machine"),
    (("dress", "closet", "wardrobe"), "mdi:hanger"),
    (("garage",), "mdi:garage"),
    (("gym", "sport"), "mdi:dumbbell"),
    (("tv", "media", "cinema"), "mdi:television"),
]


def guess_icon(name: str) -> str:
    """Guess a room icon from its name."""
    lower = (name or "").lower()
    for keywords, icon in ICON_KEYWORDS:
        if any(k in lower for k in keywords):
            return icon
    return "mdi:floor-plan"
