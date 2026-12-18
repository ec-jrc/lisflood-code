"""

Copyright 2019 European Union

Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission  subsequent versions of the EUPL (the "Licence");

You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:

https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt

Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed on an "AS IS" basis,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

"""
from __future__ import absolute_import

import numpy as np

from ..global_modules.settings import MaskInfo
from . import HydroModule
from numba import njit
from .numba_helpers import are_float64, are_float64_arrays


# Compiled expressions

def _open_water_and_sealed_soil_expr(Rain, SnowMelt, EWRef, SMaxSealed, CumInterSealed, DirectRunoffFraction,
                                     WaterFraction, zero):
    # zero: lower bound 0, a number or a map of zeros of the model data type
    RainSnowmelt = np.maximum(Rain + SnowMelt, zero)
    EWaterAct = np.minimum(EWRef, RainSnowmelt)
    EWaterAct = np.maximum(EWaterAct * 1.0, zero)
    InterSealed = np.maximum(SMaxSealed - CumInterSealed, zero)
    InterSealed = np.minimum(InterSealed, RainSnowmelt)
    CumInterSealed += InterSealed
    TASealed = np.maximum(np.minimum(CumInterSealed, EWRef), zero)
    CumInterSealedNew = np.maximum(CumInterSealed - TASealed, zero)
    DirectRunoff = DirectRunoffFraction * (RainSnowmelt - InterSealed) + WaterFraction * (RainSnowmelt - EWaterAct)
    return RainSnowmelt, EWaterAct, InterSealed, TASealed, CumInterSealedNew, DirectRunoff


_open_water_and_sealed_soil_kernel = njit(parallel=True, fastmath=False, cache=True)(_open_water_and_sealed_soil_expr)


def open_water_and_sealed_soil(Rain, SnowMelt, EWRef, SMaxSealed, CumInterSealed, DirectRunoffFraction, WaterFraction):
    """ Water balance of the open water and sealed soil fractions for one time step [mm]: the water available
    (rain + snow melt, not below 0) evaporates from open water at the potential rate EWRef (EWaterAct) and fills the
    interception storage of the sealed soil (InterSealed, at most SMaxSealed - CumInterSealed); this storage is
    evaporated at the rate EWRef (TASealed) and the rest of the water becomes direct runoff of the pixel (DirectRunoff).
    CumInterSealed (the interception storage of the sealed soil) is first increased by InterSealed in place; the
    storage after the evaporation is returned as a new array.
    Returns RainSnowmelt, EWaterAct, InterSealed, TASealed, CumInterSealed, DirectRunoff. """
    if (are_float64_arrays(Rain, SnowMelt, EWRef, CumInterSealed, DirectRunoffFraction, WaterFraction)
            and are_float64(SMaxSealed)):
        return _open_water_and_sealed_soil_kernel(Rain, SnowMelt, EWRef, SMaxSealed, CumInterSealed,
                                                  DirectRunoffFraction, WaterFraction, 0.0)
    # the maps of zeros give the results the model data type also where CumInterSealed is a number (first step)
    return _open_water_and_sealed_soil_expr(Rain, SnowMelt, EWRef, SMaxSealed, CumInterSealed, DirectRunoffFraction,
                                            WaterFraction, MaskInfo.instance().in_zero())


class opensealed(HydroModule):

    """
    # ************************************************************
    # ***** SOIL LOOP    *****************************************
    # ************************************************************
    """
    input_files_keys = {'all': []}
    module_name = 'OpenSealed'

    def __init__(self, opensealed_variable):
        self.var = opensealed_variable

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

    def dynamic(self):
        """ dynamic part of the open water and sealed soil module
        """
        # ************************************************************
        # ***** ACTUAL EVAPORATION FROM OPEN WATER AND SEALED SOIL ***
        # ************************************************************
        # NB: the helper updates self.var.CumInterSealed in place (rebound here to the same array)
        (self.var.RainSnowmelt, self.var.EWaterAct, self.var.InterSealed, self.var.TASealed, self.var.CumInterSealed,
         self.var.DirectRunoff) = open_water_and_sealed_soil(
            self.var.Rain, self.var.SnowMelt, self.var.EWRef, self.var.SMaxSealed, self.var.CumInterSealed,
            self.var.DirectRunoffFraction, self.var.WaterFraction)
        # RainSnowmelt: water available for the impervious soil and water bodies during this timestep [mm]
        # EWaterAct: actual evaporation from water is potential evaporation of water bodies
        # InterSealed: interception (in [mm] per time step) to simulate initial loss and depression storage
        # TASealed: evaporation of initial loss and depression storage using potential evaporation of water bodies
        # CumInterSealed: cumulative depression storage; evaporated water is subtracted from it
        # DirectRunoff: direct runoff during this time step [mm] (added to surface runoff later)
        # but overland routing is done separately for forest, water and sealed
        # and remaing areas
