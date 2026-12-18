"""Zernike polynomials in Noll's ordering and normalisation.

Shared by control (sensorless adaptive optics, the virtual microscope's pupil)
and processing (aberration fits from bead stacks), so both use one basis.

* :func:`noll_to_nm` -- Noll index ``j`` to radial order ``n`` and azimuthal
  frequency ``m``; ``m > 0`` is the cosine term, ``m < 0`` the sine term.
* :func:`zernike` -- the polynomial, normalised to unit RMS over the unit
  disk, so ``sum(c_j ** 2) ** 0.5`` is the RMS wavefront error of
  ``sum(c_j * Z_j)``.
* :data:`MODE_NAMES` -- plain names of the low orders.

Ref.: R. J. Noll, "Zernike polynomials and atmospheric turbulence",
J. Opt. Soc. Am. 66, 207 (1976), doi:10.1364/JOSA.66.000207.

Angles are in image coordinates (x = column, y = row), so the sign of the
odd modes depends on how a pupil is mapped onto a corrector.
"""

from __future__ import annotations

import math

import numpy as np

MODE_NAMES = {
    1: "piston",
    2: "tilt (x)",
    3: "tilt (y)",
    4: "defocus",
    5: "astigmatism (oblique)",
    6: "astigmatism (vertical)",
    7: "coma (vertical)",
    8: "coma (horizontal)",
    9: "trefoil (vertical)",
    10: "trefoil (oblique)",
    11: "spherical (primary)",
    12: "secondary astigmatism (vertical)",
    13: "secondary astigmatism (oblique)",
    22: "spherical (secondary)",
}


def noll_to_nm(j: int) -> tuple[int, int]:
    """Noll index to ``(n, m)``; ``m > 0`` is the cosine, ``m < 0`` the sine term."""
    if j < 1:
        raise ValueError("Noll indices start at 1")
    n, j1 = 0, j - 1
    while j1 > n:
        n += 1
        j1 -= n
    m = (-1) ** j * ((n % 2) + 2 * int((j1 + ((n + 1) % 2)) / 2))
    return n, m


def zernike(j: int, rho: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """Noll-normalised Zernike polynomial (unit RMS over the unit disk)."""
    n, m = noll_to_nm(j)
    am = abs(m)
    radial = np.zeros_like(rho, dtype=np.float64)
    for k in range((n - am) // 2 + 1):
        coefficient = (-1) ** k * math.factorial(n - k) / (
            math.factorial(k)
            * math.factorial((n + am) // 2 - k)
            * math.factorial((n - am) // 2 - k)
        )
        radial += coefficient * rho ** (n - 2 * k)
    if m == 0:
        return math.sqrt(n + 1) * radial
    angular = np.cos(am * theta) if m > 0 else np.sin(am * theta)
    return math.sqrt(2 * (n + 1)) * radial * angular
