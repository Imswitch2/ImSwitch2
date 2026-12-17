"""What the storage-profile UI needs, without Qt.

Two small pieces, both pure so they are tested without a display:

* :func:`profile_choices` -- the entries of the Recording panel's "Storage"
  combo for one file format: every profile, whether it can be written as that
  format here, and the tooltip (the reason when it cannot, the profile's
  description otherwise).
* :class:`ProfileEditor` -- the list of user profiles behind
  Preferences > Storage profiles…: new, duplicate, delete, update from a form,
  validate live, save. Built-in profiles are listed but never changed.

The profile rules themselves (what is valid, what a format can hold) stay in
``storage_profiles.py``; this module only asks it.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import storage_profiles as _sp

__all__ = ["ProfileChoice", "ProfileEditor", "SHUFFLE_CHOICES", "codec_choices",
           "profile_choices", "profile_to_form"]

#: The shuffle tri-state of the form, in the order the dialog lists it.
SHUFFLE_CHOICES = ("format default", "on", "off")


@dataclass(frozen=True)
class ProfileChoice:
    name: str
    enabled: bool
    tooltip: str
    builtin: bool = False


def profile_choices(fmt: Any, *, ram: bool = False, current: Optional[str] = None,
                    path: Optional[str] = None) -> List[ProfileChoice]:
    """Every profile as a combo entry for the file format ``fmt``.

    A profile the format or this installation cannot write is ``enabled=False``
    with the reason as tooltip. ``current`` is the name the computer has
    chosen: when no profile has that name (a user profile deleted since) it is
    still listed, disabled, so the panel shows what a recording would use and
    why that fails, instead of silently showing another profile."""
    profiles, problems = _sp.all_profiles(path)
    choices: List[ProfileChoice] = []
    for profile in profiles:
        ok, why = _sp.availability(profile, fmt, ram=ram)
        tip = profile.description or profile.name
        choices.append(ProfileChoice(
            profile.name, ok, tip if ok else why,
            builtin=_sp.builtin_profile(profile.name) is not None))
    if current and current not in {c.name for c in choices}:
        why = f'There is no storage profile called {current!r}.'
        if problems:
            why += ' ' + ' | '.join(problems)
        choices.append(ProfileChoice(current, False, why))
    return choices


def codec_choices() -> Tuple[str, ...]:
    """Codecs valid for at least one file format, in the library's order."""
    held = set()
    for codecs in _sp._FORMAT_CODECS.values():
        held.update(codecs)
    return tuple(c for c in _sp.CODECS if c in held)


# --------------------------------------------------------------------------
# the form

def profile_to_form(profile: _sp.StorageProfile) -> Dict[str, str]:
    """The text values of the edit form for ``profile``."""
    return {
        "name": profile.name,
        "codec": profile.codec,
        "level": "" if profile.level is None else str(profile.level),
        "shuffle": SHUFFLE_CHOICES[0] if profile.shuffle is None
        else SHUFFLE_CHOICES[1 if profile.shuffle else 2],
        "chunk_frames": "0" if profile.chunk_frames is None else str(profile.chunk_frames),
        "description": profile.description,
    }


def _whole_number(text: str, label: str, errors: List[str]) -> Optional[int]:
    text = str(text).strip()
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        errors.append(f'{label} must be a whole number, not {text!r}')
        return None


def _profile_from_form(form: Mapping[str, Any], base: Optional[_sp.StorageProfile],
                       errors: List[str]) -> Optional[_sp.StorageProfile]:
    level = _whole_number(form.get("level", ""), "level", errors)
    frames = _whole_number(form.get("chunk_frames", "0"), "chunk frames", errors)
    if frames == 0:
        frames = None            # 0 = automatic
    elif frames is not None and frames < 0:
        errors.append('chunk frames must be 0 (automatic) or a positive whole number')
    shuffle_text = str(form.get("shuffle", SHUFFLE_CHOICES[0]))
    if shuffle_text not in SHUFFLE_CHOICES:
        errors.append(f'shuffle must be one of {", ".join(SHUFFLE_CHOICES)}')
        shuffle = None
    else:
        shuffle = (None, True, False)[SHUFFLE_CHOICES.index(shuffle_text)]
    if errors:
        return None
    try:
        return _sp.StorageProfile(
            name=str(form.get("name", "")), codec=str(form.get("codec", "default")),
            level=level, shuffle=shuffle, chunk_frames=frames,
            # The form has no field for these; an edited profile keeps them.
            chunk_bytes=base.chunk_bytes if base is not None else None,
            dtype=base.dtype if base is not None else "native",
            description=str(form.get("description", "")))
    except _sp.StorageProfileError as error:
        errors.extend(str(error).split(": ", 1)[-1].split("; "))
        return None


# --------------------------------------------------------------------------
# the editor

class ProfileEditor:
    """User profiles being edited. Nothing touches the file until :meth:`save`."""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        user, self.load_problems = _sp.load_user_profiles(path)
        self._user: List[_sp.StorageProfile] = list(user)
        # current name -> the name the profile has in the file, for those that
        # came from the file (see :meth:`renames`).
        self._file_names: Dict[str, str] = {p.name: p.name for p in user}

    # -- listing ---------------------------------------------------------

    @property
    def user_profiles(self) -> Tuple[_sp.StorageProfile, ...]:
        return tuple(self._user)

    def names(self) -> List[str]:
        """Built-ins first, then the user's."""
        return [p.name for p in _sp.BUILTIN_PROFILES] + [p.name for p in self._user]

    def is_builtin(self, name: str) -> bool:
        return _sp.builtin_profile(name) is not None

    def get(self, name: str) -> Optional[_sp.StorageProfile]:
        found = _sp.builtin_profile(name)
        if found is not None:
            return found
        return next((p for p in self._user if p.name == name), None)

    # -- changing --------------------------------------------------------

    def _free_name(self, stem: str) -> str:
        taken = {n.casefold() for n in self.names()}
        if stem.casefold() not in taken:
            return stem
        number = 2
        while f'{stem} {number}'.casefold() in taken:
            number += 1
        return f'{stem} {number}'

    def new(self) -> _sp.StorageProfile:
        """Add a fresh profile (Default's behaviour, a free name) and return it."""
        profile = _sp.StorageProfile(self._free_name("New profile"))
        self._user.append(profile)
        return profile

    def duplicate(self, name: str) -> _sp.StorageProfile:
        """Add a copy of ``name`` (built-in or user) under a free name."""
        source = self.get(name)
        if source is None:
            raise _sp.StorageProfileError(f'There is no storage profile called {name!r}.')
        profile = replace(source, name=self._free_name(f'{source.name} copy'))
        self._user.append(profile)
        return profile

    def delete(self, name: str) -> None:
        if self.is_builtin(name):
            raise _sp.StorageProfileError(f'{name!r} is built in and cannot be deleted.')
        before = len(self._user)
        self._user = [p for p in self._user if p.name != name]
        if len(self._user) == before:
            raise _sp.StorageProfileError(f'There is no user storage profile called {name!r}.')

    def validate(self, original_name: Optional[str], form: Mapping[str, Any]
                 ) -> Tuple[Optional[_sp.StorageProfile], List[str]]:
        """``(profile, errors)`` for ``form`` replacing ``original_name``.
        ``profile`` is None exactly when ``errors`` is not empty. Does not
        change the editor."""
        errors: List[str] = []
        if original_name is not None and self.is_builtin(original_name):
            return None, [f'{original_name!r} is built in and cannot be edited; '
                          f'duplicate it first.']
        base = self.get(original_name) if original_name is not None else None
        profile = _profile_from_form(form, base, errors)
        if profile is not None:
            name = profile.name.casefold()
            if _sp.builtin_profile(profile.name) is not None:
                errors.append(f'{profile.name!r} is a built-in profile; choose another name')
            elif any(p.name.casefold() == name and p.name != original_name
                     for p in self._user):
                errors.append(f'there is already a profile called {profile.name!r}')
        if errors:
            return None, errors
        return profile, []

    def update(self, original_name: str, form: Mapping[str, Any]) -> _sp.StorageProfile:
        """Replace the user profile ``original_name`` by the one ``form``
        describes. Raises :class:`StorageProfileError` listing every error."""
        profile, errors = self.validate(original_name, form)
        if profile is None:
            raise _sp.StorageProfileError('; '.join(errors))
        for index, existing in enumerate(self._user):
            if existing.name == original_name:
                self._user[index] = profile
                if profile.name != original_name and original_name in self._file_names:
                    self._file_names[profile.name] = self._file_names.pop(original_name)
                return profile
        raise _sp.StorageProfileError(f'There is no user storage profile called {original_name!r}.')

    def renames(self) -> Dict[str, str]:
        """``{name in the file: name now}`` for profiles renamed since the
        file was read, so a choice of the old name can follow the rename."""
        return {old: new for new, old in self._file_names.items() if old != new}

    def format_notes(self, profile: _sp.StorageProfile) -> List[str]:
        """One line per file format this profile cannot be written as here
        (information, not an error: the profile is saved anyway)."""
        notes = []
        for fmt in _sp.FORMATS:
            ok, why = _sp.availability(profile, fmt)
            if not ok:
                notes.append(f'{fmt}: {why}')
        return notes

    # -- saving ----------------------------------------------------------

    def save(self) -> None:
        """Write the user profiles file. Raises StorageProfileError / OSError."""
        _sp.save_user_profiles(self.path, self._user)
        self._file_names = {p.name: p.name for p in self._user}
