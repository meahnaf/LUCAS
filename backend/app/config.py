import os

from dotenv import load_dotenv

load_dotenv()


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Set {name} before starting LUCAS")
    return value


def positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be at least 1")
    return value


# Site IDs partition stored documents. Labels can change without moving data.
SITES = {
    "chinchinmelbourne": "CHINCHIN MELBOURNE",
    "chinchinsydney": "CHINCHIN SYDNEY",
    "grillamericano": "GRILL AMERICANO",
    "society": "SOCIETY",
    "lillian": "LILLIAN",
    "yakimono": "YAKIMONO",
    "babypizza": "BABY PIZZA",
    "hawkerhall": "HAWKER HALL",
    "kisume": "KISUME",
    "tomboden": "TOMBO DEN",
    "maisonbatard": "MAISON BÂTARD",
    "global": "HEAD OFFICE",
}

MAX_FILES = 20
MAX_FILE_SIZE = 32 * 1024 * 1024
MAX_UPLOAD_SIZE = 64 * 1024 * 1024
MAX_DOWNLOAD_SIZE = 256 * 1024 * 1024
MAX_MESSAGE_LENGTH = 2000
