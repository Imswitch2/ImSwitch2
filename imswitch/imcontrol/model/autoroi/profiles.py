"""A learned target, saved under a name ("My mitotic cells").

A profile holds the proposer settings and every answer the user gave (the
feature vector, accept or reject, when), not a trained model: the model is
refitted from the answers when the profile is loaded, so a profile works
with either learner and survives a scikit-learn upgrade. Feature names are
stored and checked, so answers recorded with other features are not mixed
in silently.

Files: ``<user folder>/config/autoroi_profiles/<name>.json``.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

import numpy as np

from imswitch.imcontrol.model.autoroi.proposer import FEATURE_NAMES, ProposerSettings

PROFILE_KIND = "imswitch-autoroi-profile"
PROFILE_VERSION = 1


@dataclass
class Answer:
    features: np.ndarray
    accepted: bool
    time: float = field(default_factory=time.time)


@dataclass
class TargetProfile:
    name: str
    settings: ProposerSettings = field(default_factory=ProposerSettings)
    answers: list = field(default_factory=list)          # [Answer]
    feature_names: tuple = FEATURE_NAMES
    created: float = field(default_factory=time.time)

    @property
    def positives(self) -> int:
        return sum(1 for a in self.answers if a.accepted)

    @property
    def negatives(self) -> int:
        return sum(1 for a in self.answers if not a.accepted)

    def arrays(self) -> tuple[np.ndarray, np.ndarray]:
        if not self.answers:
            return np.zeros((0, len(self.feature_names))), np.zeros(0, dtype=bool)
        X = np.array([a.features for a in self.answers], dtype=np.float64)
        y = np.array([a.accepted for a in self.answers], dtype=bool)
        return X, y

    def to_dict(self) -> dict:
        return {"kind": PROFILE_KIND, "version": PROFILE_VERSION, "name": self.name,
                "created": self.created, "settings": self.settings.to_dict(),
                "feature_names": list(self.feature_names),
                "answers": [{"features": [round(float(v), 6) for v in a.features], "accepted": bool(a.accepted),
                             "time": float(a.time)} for a in self.answers]}

    @classmethod
    def from_dict(cls, data: dict) -> "TargetProfile":
        if data.get("kind") != PROFILE_KIND:
            raise ValueError("not an Auto ROI profile (its \"kind\" is "
                             f"{data.get('kind')!r}, expected {PROFILE_KIND!r})")
        names = tuple(data.get("feature_names") or ())
        if names != FEATURE_NAMES:
            raise ValueError(f"profile {data.get('name')!r} was recorded with features {list(names)}; this "
                             f"version measures {list(FEATURE_NAMES)}. Its answers cannot be reused: start a new "
                             "profile")
        answers = [Answer(np.asarray(a["features"], dtype=np.float64), bool(a["accepted"]),
                          float(a.get("time", 0.0))) for a in data.get("answers") or ()]
        return cls(name=str(data.get("name") or "unnamed"), settings=ProposerSettings.from_dict(data.get("settings")),
                   answers=answers, created=float(data.get("created", time.time())))


def profile_dir(root: str | None = None) -> str:
    if root is None:
        from imswitch.imcommon.model import dirtools

        root = dirtools.UserFileDirs.Config
    return os.path.join(root, "autoroi_profiles")


def _file_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .") or "profile"
    return stem + ".json"


def save_profile(profile: TargetProfile, root: str | None = None) -> str:
    folder = profile_dir(root)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, _file_name(profile.name))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(profile.to_dict(), handle, indent=1)
    os.replace(tmp, path)
    return path


def load_profile(name_or_path: str, root: str | None = None) -> TargetProfile:
    path = name_or_path if os.path.isfile(name_or_path) else os.path.join(profile_dir(root), _file_name(name_or_path))
    with open(path, encoding="utf-8") as handle:
        return TargetProfile.from_dict(json.load(handle))


def list_profiles(root: str | None = None) -> list[str]:
    folder = profile_dir(root)
    if not os.path.isdir(folder):
        return []
    names = []
    for entry in sorted(os.listdir(folder)):
        if not entry.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, entry), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if data.get("kind") == PROFILE_KIND:
            names.append(str(data.get("name") or entry[:-5]))
    return names
