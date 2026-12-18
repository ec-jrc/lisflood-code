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
from __future__ import absolute_import, print_function

import numpy as np

from lisflood.global_modules.errors import LisfloodError

from ..global_modules.add1 import loadmap
from ..global_modules.settings import MaskInfo, LisSettings
from . import HydroModule
from numba import njit
from .numba_helpers import select_float, with_numpy_where, are_float64, are_float64_arrays


# Compiled expressions

def _paddy_rice_water_use_expr(CalendarDay, RicePlantingDay1, RiceHarvestDay1, RiceFlooding, RicePercolation, RiceFraction,
                               WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, DtDay, SoilFraction, UZ, zero):
    # zero: value outside the phases, a number or a map of zeros of the model data type
    pl_20 = RicePlantingDay1 - 20
    pl_20 = select_float(pl_20 < 0, 365 + pl_20, pl_20)
    pl_10 = RicePlantingDay1 - 10
    pl_10 = select_float(pl_10 < 0, 365 + pl_10, pl_10)
    ha_20 = RiceHarvestDay1 - 20
    ha_20 = select_float(ha_20 < 0, 365 + ha_20, ha_20)
    ha_10 = RiceHarvestDay1 - 10
    ha_10 = select_float(ha_10 < 0, 365 + ha_10, ha_10)
    RiceSoilSaturationDemandM3 = (WS1 - W1) * RiceFraction * MMtoM3 * DtDay
    RiceSoilSaturationM3 = select_float((CalendarDay >= pl_20) & (CalendarDay < pl_10),
                                        0.1 * RiceSoilSaturationDemandM3,zero)
    RiceEva = np.maximum(EWRef - (ESAct + Ta), 0.0)
    RiceEvaporationDemandM3 = RiceEva * RiceFraction * MMtoM3
    RiceFloodingDemandM3 = RiceFlooding * RiceFraction * MMtoM3 * DtDay
    RiceFloodingM3 = select_float((CalendarDay >= pl_10) & (CalendarDay < RicePlantingDay1),
                                  RiceFloodingDemandM3 + RiceEvaporationDemandM3,zero)
    RiceEvaporationM3 = select_float((CalendarDay >= RicePlantingDay1) & (CalendarDay < ha_20),
                                     RiceEvaporationDemandM3,zero)
    RicePercolationDemandM3 = RicePercolation * RiceFraction * MMtoM3 * DtDay
    RicePercolationM3 = select_float((CalendarDay >= RicePlantingDay1) & (CalendarDay < ha_20),
                                     RicePercolationDemandM3,zero)
    PaddyRiceWaterAbstractionFromSurfaceWaterM3 = RiceSoilSaturationM3 + RiceFloodingM3 + RiceEvaporationM3 + RicePercolationM3
    RiceDrainageDemandM3 = (WS1 - WFC1) * RiceFraction * MMtoM3 * DtDay
    RiceDrainageM3 = select_float((CalendarDay >= ha_10) & (CalendarDay < RiceHarvestDay1),
                                  0.1 * RiceDrainageDemandM3,zero)
    UZ += select_float(SoilFraction > 0.0, (RiceDrainageM3 + RicePercolationM3) * M3toMM / SoilFraction, 0.0)
    return PaddyRiceWaterAbstractionFromSurfaceWaterM3


_paddy_rice_water_use_kernel = njit(parallel=True, fastmath=False, cache=True)(_paddy_rice_water_use_expr)
_paddy_rice_water_use_numpy = with_numpy_where(_paddy_rice_water_use_expr)


def paddy_rice_water_use(CalendarDay, RicePlantingDay1, RiceHarvestDay1, RiceFlooding, RicePercolation, RiceFraction,
                         WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, DtDay, SoilFraction, UZ):
    """ Water needed for paddy rice [m3 per time interval] taken from surface water, and drainage of the rice fields
    added to the upper zone UZ [mm] (in place). The water needed is the sum of:
    phase 1: field preparation: soil saturation (10 days, 20 days before planting);
    phase 2: flooding of the fields plus open water evaporation (10 days, 10 days before planting);
    phase 3: planting, while keeping a constant water level during the growing season: open water evaporation
    (not covered by the soil evaporation and transpiration of the soil module) and percolation (until 20 days
    before harvest).
    Phase 4: stop keeping constant water level 20 days before harvest date; phase 5: start draining 10 days before
    harvest date: drainage to field capacity of soil layers 1a and 1b, and the percolation, are added to UZ.
    Days that fall before the start of the year are wrapped (365 + day), for seasons over the year change. """
    if (are_float64_arrays(RicePlantingDay1, RiceHarvestDay1, RiceFraction, WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3,
                           M3toMM, SoilFraction, UZ)
            and are_float64(RiceFlooding, RicePercolation, DtDay) and isinstance(CalendarDay, (int, np.integer))):
        return _paddy_rice_water_use_kernel(CalendarDay, RicePlantingDay1, RiceHarvestDay1, RiceFlooding, RicePercolation,
                                            RiceFraction, WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, DtDay,
                                            SoilFraction, UZ, 0.0)
    return _paddy_rice_water_use_numpy(CalendarDay, RicePlantingDay1, RiceHarvestDay1, RiceFlooding, RicePercolation,
                                       RiceFraction, WS1, W1, WFC1, EWRef, ESAct, Ta, MMtoM3, M3toMM, DtDay,
                                       SoilFraction, UZ, MaskInfo.instance().in_zero())


class riceirrigation(HydroModule):
    """
    # ************************************************************
    # ***** Rice irrigation   ************************************
    # ************************************************************
    """
    input_files_keys = {'riceIrrigation': ['RiceFlooding', 'RicePercolation', 'RicePlantingDay1',
                                           'RiceHarvestDay1', 'RicePlantingDay2', 'RiceHarvestDay2']}
    module_name = 'RiceIrrigation'

    def __init__(self, riceirrigation_variable):
        self.var = riceirrigation_variable

    # --------------------------------------------------------------------------
    # --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the rice irrigation module
        """
        maskinfo = MaskInfo.instance()
        self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3 = maskinfo.in_zero()
        settings = LisSettings.instance()
        option = settings.options
        if option['riceIrrigation']:
            if not option['wateruse']:
                # flag with an error message and STOP:
                # riceIrrigation ON MUST HAVE wateruse option ON
                msg = "riceIrrigation module ON MUST HAVE wateruse option ON in setting file"
                raise LisfloodError(msg)

            # ************************************************************
            # ***** PADDY RICE IRRIGATION AND ABSTRACTION ******************
            # ************************************************************

            # Additional water for paddy rice cultivation is calculated seperately, as well as additional open water evaporation from rice fields
            self.var.RiceFlooding = loadmap('RiceFlooding')
            # 10 mm for 10 days (total 10cm water)
            self.var.RicePercolation = loadmap('RicePercolation')
            # FAO: percolation for heavy clay soils: PERC = 2 mm/day

            self.var.RicePlantingDay1 = loadmap('RicePlantingDay1')
            # starting day (of the year) of first rice planting
            self.var.RiceHarvestDay1 = loadmap('RiceHarvestDay1')
            # starting day (of the year) of first rice harvest

            self.var.RicePlantingDay2 = loadmap('RicePlantingDay2')
            # starting day (of the year) of second rice planting
            self.var.RiceHarvestDay2 = loadmap('RiceHarvestDay2')
            # starting day (of the year) of 2nd rice harvest

    def dynamic(self):
        """ dynamic part of the rice irrigation routine
           inside the water abstraction routine
        """
        settings = LisSettings.instance()
        option = settings.options
        maskinfo = MaskInfo.instance()
        if option['riceIrrigation']:
            veg = "Rainfed_prescribed" # ONCE RICE IS SIMULATED IN EPIC, THIS MODULE SHOULD BE SKIPPED WHEN EPIC IS ON!
            iveg, ilanduse, _ = self.var.get_landuse_and_indexes_from_vegetation_GLOBAL(veg)
 
            # water needed for paddy rice is assumed to consist of:
            # phase 1: field preparation: soil saturation (assumed to happen in 10 days, 20 days before planting)
            # phase 2: flood fields (assumed to happen in 10 days, 10 days before planting)
            # phase 3: planting, while keep constant water level during growing season (open water evaporation)
            # phase 4: stop keeping constant water level 20 days before harvest date
            # phase 5: start draining 10 days before harvest date
            
            # The phases below are evaluated in paddy_rice_water_use (compiled expressions at the top of this file):
            # ORIGINAL
            #RiceSoilSaturationDemandM3 = (self.var.WS1[ilanduse] - self.var.W1[iveg] + self.var.WS2[ilanduse] - self.var.W2[iveg]) * self.var.RiceFraction * self.var.MMtoM3 * self.var.DtDay
            # this part is using the whole other fraction to calculate the demand -> an rice only soil part is needed
            # RiceIrrigationDemandM3 unit is m3 per time interval [m3/dt]
            # EDITED on Jan 15th 2022: saturation demand is computed considering only soil layers 1a and 1b (NO 2)
            # this part is using the whole other fraction to calculate the demand -> an rice only soil part is needed
            # RiceIrrigationDemandM3 unit is m3 per time interval [m3/dt]
            # for Europe ok, but for Global planting can be on the 330 and harvest on the 90, so harvest < planting
            # or riceplanting = 5 => riceplanting -20 =350 ==> riceplanting < riceplanting -20
            # phase 1: field preparation: soil saturation (assumed to happen in 10 days, 20 days before planting)
            # should not happen, but just to be sure that this doesnt go <0
            # part of the evaporation is already taken out in soil module!
            # substracting the soil evaporation and transpiration which was already taken off in the soil module
            # phase 2: flood fields (assumed to happen in 10 days, 10 days before planting)
            # part of the evaporation is already taken out in soil module!
            # assumption is that a fixed water layer is kept on the rice fields, totalling RiceFlooding*10 in mmm (typically 50 or 100 mm)
            # application is spread out over 10 days
            # open water evaporation at the same time
            # phase 3: planting, while keep constant water level during growing season (open water evaporation)
            # substracting the soil evaporation which was already taken off in the soil module (also transpitation should be tyaken off )
            # FAO: percolation for heavy clay soils: PERC = 2 mm/day
            # m3 water needed for paddyrice
            # phase 4: stop keeping constant water level 20 days before harvest date
            # phase 5: start draining 10 days before harvest date
            # RiceDrainageM3=if((CalendarDay ge (RiceHarvestDay1-10)) and (CalendarDay le RiceHarvestDay1),(WS1-WFC1+WS2-WFC2)*RiceFraction*MMtoM3,0)
            # ORIGINAL: DRAINAGE from all the soil layers
            #RiceDrainageDemandM3 = (self.var.WS1[ilanduse] - self.var.WFC1[ilanduse] + self.var.WS2[ilanduse] - \
            #   self.var.WFC2[ilanduse]) * self.var.RiceFraction * self.var.MMtoM3 * self.var.DtDay  # m3 per time interval
            # EDITED on January 15th 2022: DRAINAGE from layers 1a and 1b (NO 2)
            # drainage until FC to soil/groundwater at end of season
            # assumption that the last weeks before harvest the 50mm water layer is completely evaporating
            # needs to be transported to channel system or being drained
            # NB: the helper updates self.var.UZ.values[iveg] in place
            self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3 = paddy_rice_water_use(
                self.var.CalendarDay, self.var.RicePlantingDay1, self.var.RiceHarvestDay1, self.var.RiceFlooding,
                self.var.RicePercolation, self.var.RiceFraction, self.var.WS1.values[ilanduse], self.var.W1.values[iveg],
                self.var.WFC1.values[ilanduse], self.var.EWRef, self.var.ESAct.values[iveg], self.var.Ta.values[iveg],
                self.var.MMtoM3, self.var.M3toMM, self.var.DtDay, self.var.SoilFraction.values[iveg], self.var.UZ.values[iveg])
            # m3 per time interval; m3 water needed for paddyrice
            # drained water is added to Upper Zone
            