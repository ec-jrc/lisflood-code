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
from nine import range

import numpy as np
from numba import njit, vectorize

from ..global_modules.add1 import loadmap
from ..global_modules.settings import MaskInfo
from ..global_modules.parallelization import get_model_dtype
from . import HydroModule


@vectorize(['float64(boolean, float64, float64)', 'float32(boolean, float32, float32)'], cache=True)
def select_float(condition, x, y):
    """ Element-wise select: x where condition is True, else y (float64 or float32 arrays).
    Defined as a numba ufunc so the compiler can merge it with the surrounding array
    expressions into a single parallel loop.
    """
    return x if condition else y


@njit(parallel=True, fastmath=False, cache=True)
def snow_three_zone_update(Tavg, Precipitation, DeltaTSnow, TempSnow, SnowFactor, TempMelt, SeasSnowMeltCoef,
               SummerSeason, DtDay, SnowCoverA, SnowCoverB, SnowCoverC):
    """ One time step of snow accumulation, melt and glacier transport in the 3 elevation zones A, B, C of each pixel.

    Written with whole-array expressions and compiled by numba. The zones are written out one after the
    other (no loop over the zones, no helper function) so that the compiler can merge the operations into
    one parallel loop over the pixels. Python float constants are float64, so float32 inputs are promoted
    to float64 in the intermediate results.

    Zone A: highest zone (temperature Tavg - DeltaTSnow)
    Zone B: middle zone (temperature at zone B equals Tavg)
    Zone C: lowest zone (temperature Tavg + DeltaTSnow)
    Returns the updated SnowCoverA, SnowCoverB, SnowCoverC and the pixel-average Snow, Rain, SnowMelt, SnowCover.
    """
    ####### added by Robert Dill, 8/7/23
    # to avoid unrealistic high snow accumulation, simulate glacier transport into lower zones
    SnowMax = 2000
    GlacierMeltCoef = 1 / 100
    #######

    # ---------- Zone A (highest) ----------
    TavgA = Tavg + DeltaTSnow * -1
    # Temperature at center of the zone
    SnowA = select_float(TavgA < TempSnow, SnowFactor * Precipitation, 0.0)
    # Precipitation is assumed to be snow if daily average temperature is below TempSnow
    # Snow is multiplied by correction factor to account for undercatch of
    # snow precipitation (which is common)
    RainA = select_float(TavgA >= TempSnow, Precipitation, 0.0)
    # if it's snowing then no rain
    SnowMeltA = (TavgA - TempMelt) * SeasSnowMeltCoef * (1 + 0.01 * RainA) * DtDay
    IceMeltA = Tavg * 7.0 * DtDay * SummerSeason
    # higher and middle zones: icemelt computed with the pixel temperature Tavg
    GlacierMeltA = np.maximum(SnowCoverA - SnowMax, 0.0) * GlacierMeltCoef
    SnowCoverA = SnowCoverA - GlacierMeltA
    SnowCoverB = SnowCoverB + GlacierMeltA
    # glacier ice is transported to the zone below and does not melt here (+ 0.0)
    SnowMeltA = np.maximum(np.minimum(SnowMeltA + IceMeltA + 0.0, SnowCoverA), 0.0)
    SnowCoverA = SnowCoverA + SnowA - SnowMeltA

    # ---------- Zone B (middle) ----------
    TavgB = Tavg + DeltaTSnow * 0
    SnowB = select_float(TavgB < TempSnow, SnowFactor * Precipitation, 0.0)
    RainB = select_float(TavgB >= TempSnow, Precipitation, 0.0)
    SnowMeltB = (TavgB - TempMelt) * SeasSnowMeltCoef * (1 + 0.01 * RainB) * DtDay
    IceMeltB = Tavg * 7.0 * DtDay * SummerSeason
    GlacierMeltB = np.maximum(SnowCoverB - SnowMax, 0.0) * GlacierMeltCoef
    SnowCoverB = SnowCoverB - GlacierMeltB
    SnowCoverC = SnowCoverC + GlacierMeltB
    SnowMeltB = np.maximum(np.minimum(SnowMeltB + IceMeltB + 0.0, SnowCoverB), 0.0)
    SnowCoverB = SnowCoverB + SnowB - SnowMeltB

    # ---------- Zone C (lowest) ----------
    TavgC = Tavg + DeltaTSnow * 1
    SnowC = select_float(TavgC < TempSnow, SnowFactor * Precipitation, 0.0)
    RainC = select_float(TavgC >= TempSnow, Precipitation, 0.0)
    SnowMeltC = (TavgC - TempMelt) * SeasSnowMeltCoef * (1 + 0.01 * RainC) * DtDay
    IceMeltC = TavgC * 7.0 * DtDay * SummerSeason
    # lowest zone: icemelt computed with the zone temperature
    GlacierMeltC = np.maximum(SnowCoverC - SnowMax, 0.0) * GlacierMeltCoef
    SnowCoverC = SnowCoverC - GlacierMeltC
    # lowest zone: the glacier ice melts here
    SnowMeltC = np.maximum(np.minimum(SnowMeltC + IceMeltC + GlacierMeltC, SnowCoverC), 0.0)
    SnowCoverC = SnowCoverC + SnowC - SnowMeltC

    # ---------- Pixel averages over the 3 zones ----------
    Snow = (0.0 + SnowA + SnowB + SnowC) / 3
    Rain = (0.0 + RainA + RainB + RainC) / 3
    SnowMelt = (0.0 + SnowMeltA + SnowMeltB + SnowMeltC) / 3
    SnowCover = (0.0 + SnowCoverA + SnowCoverB + SnowCoverC) / 3
    return SnowCoverA, SnowCoverB, SnowCoverC, Snow, Rain, SnowMelt, SnowCover


class snow(HydroModule):

    """
    # ************************************************************
    # ***** RAIN AND SNOW *****************************************
    # ************************************************************

    # Domain: snow calculations evaluated for center points of 3 sub-pixel
    # snow zones A, B, and C, which each occupy one-third of the pixel surface
    #
    # Variables 'snow' and 'rain' at end of this module are the pixel-average snowfall and rain
    #
    # Zone A: lower third
    # Zone B: center third
    # Zone C: upper third
    """
    input_files_keys = {'all': ['ElevationStD', 'TemperatureLapseRate', 'SnowSeasonAdj',
                                'TempSnow', 'SnowFactor', 'SnowMeltCoef', 'TempMelt',
                                'SnowCoverAInitValue', 'SnowCoverBInitValue', 'SnowCoverCInitValue']}
    module_name = 'Snow'

    def __init__(self, snow_variable):
        self.var = snow_variable

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the snow module
        """
        maskinfo = MaskInfo.instance()
        self.var.DeltaTSnow = 0.9674 * loadmap('ElevationStD') * loadmap('TemperatureLapseRate')

        # Difference between (average) air temperature at average elevation of
        # pixel and centers of upper- and lower elevation zones [deg C]
        # ElevationStD:   Standard Deviation of the DEM from Bodis (2009)
        # 0.9674:    Quantile of the normal distribution: u(0,833)=0.9674
        #              to split the pixel in 3 equal parts.
        self.var.SnowDayDegrees = 360 / 365.25
        # day of the year to degrees: the sine function returning the snowmelt coefficient has annual periodicity

        # First and last day-of-year for the "summer icemelt season" (approx. 1/4 year over summer) in the Northern (N) and Southern (S) hemispheres
        self.icemelt_start_N, self.icemelt_end_N = 165, 257 # first and last day-of-year for summer icemelt in the Northern hemisphere
        self.icemelt_start_S, self.icemelt_end_S = 347, 74 # first and last day-of-year for summer icemelt in the Southern hemisphere (+182 days wrt N)

        self.var.IceDayDegrees = 2 * self.var.SnowDayDegrees
        # days of summer (15th June-15th Sept.) to degrees: the sine function returning the icemelt coeff. has 1/2 year period, so it makes 1/2 cycle in 1 summer season
        self.var.SnowSeason = loadmap('SnowSeasonAdj') * 0.5
        # default value of range  of seasonal melt factor is set to 1
        # 0.5 x range of sinus function [-1,1]
        self.var.TempSnow = loadmap('TempSnow')
        self.var.SnowFactor = loadmap('SnowFactor')
        self.var.SnowMeltCoef = loadmap('SnowMeltCoef')
        self.var.TempMelt = loadmap('TempMelt')

        SnowCoverAInit = loadmap('SnowCoverAInitValue')
        SnowCoverBInit = loadmap('SnowCoverBInitValue')
        SnowCoverCInit = loadmap('SnowCoverCInitValue')
        self.var.SnowCoverS = [SnowCoverAInit, SnowCoverBInit, SnowCoverCInit]

        # initial snow depth in elevation zones A, B, and C, respectively  [mm]
        self.var.SnowCoverInit = (SnowCoverAInit + SnowCoverBInit + SnowCoverCInit) / 3
        # Pixel-average initial snow cover: average of values in 3 elevation zones
        self.var.SnowCover = maskinfo.in_zero()
        self.var.Snow = maskinfo.in_zero()
        self.var.Rain = maskinfo.in_zero()
        self.var.SnowMelt = maskinfo.in_zero()

    def dynamic(self):
        """ dynamic part of the snow module
        """
        # Snowmelt
        hemisphere_N = self.var.lat_rad > 0
        snowmelt_coeff = np.sin(np.radians((self.var.CalendarDay - 81) * self.var.SnowDayDegrees))

        SeasSnowMeltCoef = self.var.SnowSeason * np.where(hemisphere_N, snowmelt_coeff, -snowmelt_coeff) + self.var.SnowMeltCoef # N and S hemispheres have opposite-sign cycles

        # Icemelt
        #####################################################
        # Check if the current day is in the "summer icemelt season" for the Northern (N) and Southern (S) hemispheres
        is_summer_icemelt_N = (self.var.CalendarDay > self.icemelt_start_N) & (self.var.CalendarDay < self.icemelt_end_N)
        is_summer_icemelt_S = (self.var.CalendarDay > self.icemelt_start_S) | (self.var.CalendarDay < self.icemelt_end_S)
        # Icemelt coefficient: the sine function is the same for both hemispheres due to the imposed 1/2 periodicity; the mask is shifted 6 months
        _ice_melt_coeff = np.sin(np.radians((self.var.CalendarDay - self.icemelt_start_N) * self.var.IceDayDegrees))
        ice_melt_coeff_N = _ice_melt_coeff if is_summer_icemelt_N else 0
        ice_melt_coeff_S = _ice_melt_coeff if is_summer_icemelt_S else 0
        SummerSeason = np.where(hemisphere_N, ice_melt_coeff_N, ice_melt_coeff_S)

        #####################################################
        # Bugfix for global simulations - LA 17/7/2018 - uncomment to make it work
        # This bugfix is on hold waiting for approval from main developer
        # Constants
        #SVE= 127.5     # Shifted Vernal Equinox (in days) = Vernal Equinox (20 March) + day shift to have the peak of Summer season on a desired day (9th August instead of 21 June)
        #Sc = 1361      # Solar constant (not really important in this case, as long as it is divided by a meaningful scale parameter)
        #SCp= 400       # Scale parameter of the SummerSeason coefficient
        #SHp= 0.6       # Shape parameter of the SummerSeason coefficient

        #LatRad = 2*np.pi*self.var.lat_rad/360  #Latitude in radians
        #Dec = np.arcsin(0.3987*np.sin(2*np.pi*(self.var.CalendarDay-SVE)/365.25)) #Declination (i.e., CalendarDay in radians)
        
        #H1 = np.arccos(np.sign(-1*np.tan(Dec)*np.tan(LatRad)))
        #H0 = np.arccos(-1*np.tan(Dec)*np.tan(LatRad))
        
        #SSc1=np.maximum(0,Sc/np.pi*(H1*np.sin(LatRad)*np.sin(Dec)+np.sin(H1)*np.cos(LatRad)*np.cos(Dec))/SCp-SHp)
        #SSc0=np.maximum(0,Sc/np.pi*(H0*np.sin(LatRad)*np.sin(Dec)+np.sin(H0)*np.cos(LatRad)*np.cos(Dec))/SCp-SHp)
        
        #mask = np.absolute(-1*np.tan(Dec)*np.tan(LatRad))>1
        # SScoef=np.where(mask,SSc1,SSc0) # org
        #SummerSeason=np.where(mask,SSc1,SSc0) # changed name back to SummerSeason

        ########################################################
        #Previous version with hardcoded dates:
        #if (self.var.CalendarDay > 165) and (self.var.CalendarDay < 260):
        #    SummerSeason = np.sin(math.radians((self.var.CalendarDay - 165) * self.var.IceDayDegrees))
        #else:
        #    SummerSeason = 0.0
        ########################################################

        # Snow accumulation, melt and glacier transport in the 3 elevation zones: see snow_three_zone_update()
        # the compiled function needs arrays: a constant initial snow cover (scalar) is expanded to the mask
        maskinfo = MaskInfo.instance()
        SnowCoverA, SnowCoverB, SnowCoverC = [
            SnowCoverS if isinstance(SnowCoverS, np.ndarray) else SnowCoverS + maskinfo.in_zero()
            for SnowCoverS in self.var.SnowCoverS]
        SnowCoverA, SnowCoverB, SnowCoverC, Snow, Rain, SnowMelt, SnowCover = snow_three_zone_update(
            self.var.Tavg, self.var.Precipitation, self.var.DeltaTSnow, self.var.TempSnow, self.var.SnowFactor,
            self.var.TempMelt, SeasSnowMeltCoef, SummerSeason, self.var.DtDay,
            SnowCoverA, SnowCoverB, SnowCoverC)
        self.var.SnowCoverS = [SnowCoverA, SnowCoverB, SnowCoverC]
        # pixel averages keep the model precision (no-op for float64)
        model_dtype = get_model_dtype()
        self.var.Snow = Snow.astype(model_dtype, copy=False)
        self.var.Rain = Rain.astype(model_dtype, copy=False)
        self.var.SnowMelt = SnowMelt.astype(model_dtype, copy=False)
        self.var.SnowCover = SnowCover.astype(model_dtype, copy=False)

        # total precipitation in pixel [mm]
        # cumulate value
        self.var.TotalPrecipitation += self.var.Snow + self.var.Rain
        # computational step value 
        self.var.TotalPrecipitationWB = self.var.Snow + self.var.Rain        
