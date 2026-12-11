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

import os
import warnings

from pcraster import boolean, nominal, ifthen, defined, areamaximum, downstream, cover, lddrepair, ifthenelse, upstream, \
    scalar, accuflux, celllength, windowtotal, areaaverage, pcr2numpy
from pcraster.operators import pcrDiv
import numpy as np
from numba import njit, prange
from netCDF4 import Dataset

from ..global_modules.add1 import loadmap, decompress, compressArray, readnetcdf, readmapsparse
from ..global_modules.settings import get_calendar_type, calendar_inconsistency_warning, LisSettings, MaskInfo
from . import HydroModule
from ..global_modules.netcdf import xarray_reader
from ..global_modules.errors import LisfloodError

try:
    from ..global_modules.earthkit_network import (
        earthkit_available, ek_upstream_sum,
    )
except ImportError:  # pragma: no cover - earthkit-hydro not installed
    earthkit_available = lambda: False
    ek_upstream_sum = None


@njit(parallel=True, fastmath=False, cache=True)
def computeLivestockDemand(LivestockDemandMM, LivestockConsumptiveUseFraction,
                           FractionGroundwaterUsed, FractionSurfaceWaterUseDomLivInd,
                           FractionNonConventionalWaterUsed, MMtoM3):
    """Per-pixel livestock water demand (LIVESTOCK section of waterabstraction.dynamic).

    Numba-parallel port of the original elementwise numpy block; the arithmetic
    is line-for-line identical (array expressions, auto-parallelized by numba's
    parallel=True). Governed by the numCPUs_parallelNumba thread setting
    (numba.set_num_threads, applied centrally at startup).
    """
    consumption_required_livestock_MM = LivestockDemandMM * LivestockConsumptiveUseFraction
    consumption_GW_livestock_MM = consumption_required_livestock_MM * FractionGroundwaterUsed
    consumption_SW_required_livestock_MM = consumption_required_livestock_MM * FractionSurfaceWaterUseDomLivInd
    # consumption_NC_required_livestock_MM = consumption_required_livestock_MM * FractionNonConventionalWaterUsed  # (dead local in the original; never consumed downstream)
    abstraction_required_livestock_M3 = LivestockDemandMM * MMtoM3
    abstraction_GW_livestock_M3 = FractionGroundwaterUsed * abstraction_required_livestock_M3
    abstraction_NC_livestock_M3 = FractionNonConventionalWaterUsed * abstraction_required_livestock_M3
    abstraction_SW_required_livestock_M3 = abstraction_required_livestock_M3 - abstraction_GW_livestock_M3 - abstraction_NC_livestock_M3
    return (consumption_GW_livestock_MM, consumption_SW_required_livestock_MM,
            abstraction_required_livestock_M3, abstraction_GW_livestock_M3,
            abstraction_SW_required_livestock_M3)


@njit(parallel=True, fastmath=False, cache=True)
def computeDomesticDemand(DomesticDemandMM, DomesticWaterSavingConstant, leak_demand_fraction,
                          DomesticConsumptiveUseFraction, FractionGroundwaterUsed,
                          FractionSurfaceWaterUseDomLivInd, FractionNonConventionalWaterUsed, MMtoM3):
    """Per-pixel domestic water demand (DOMESTIC section of waterabstraction.dynamic).

    Numba-parallel port of the original elementwise numpy block; the arithmetic
    is line-for-line identical (array expressions, auto-parallelized by numba's
    parallel=True). Governed by the numCPUs_parallelNumba thread setting.
    """
    demand_reduced_domestic_MM = DomesticDemandMM * DomesticWaterSavingConstant
    leakage_domestic_MM = leak_demand_fraction * demand_reduced_domestic_MM  # Leakage in mm per day
    abstraction_required_domestic_MM = demand_reduced_domestic_MM + leakage_domestic_MM
    abstraction_required_domestic_M3 = abstraction_required_domestic_MM * MMtoM3
    consumption_required_domestic_MM = demand_reduced_domestic_MM * DomesticConsumptiveUseFraction
    consumption_GW_domestic_MM = consumption_required_domestic_MM * FractionGroundwaterUsed
    consumption_SW_required_domestic_MM = consumption_required_domestic_MM * FractionSurfaceWaterUseDomLivInd
    abstraction_GW_domestic_M3 = FractionGroundwaterUsed * abstraction_required_domestic_M3
    abstraction_NC_domestic_M3 = FractionNonConventionalWaterUsed * abstraction_required_domestic_M3
    abstraction_SW_required_domestic_M3 = abstraction_required_domestic_M3 - abstraction_GW_domestic_M3 - abstraction_NC_domestic_M3
    return (abstraction_required_domestic_M3, consumption_GW_domestic_MM,
            consumption_SW_required_domestic_MM, abstraction_GW_domestic_M3,
            abstraction_SW_required_domestic_M3)


@njit(parallel=True, fastmath=False, cache=True)
def computeIndustryDemand(IndustrialDemandMM, IndustryConsumptiveUseFraction, FractionGroundwaterUsed,
                          FractionSurfaceWaterUseDomLivInd, FractionNonConventionalWaterUsed, MMtoM3):
    """Per-pixel industrial water demand (INDUSTRY section of waterabstraction.dynamic).

    Numba-parallel port of the original elementwise numpy block; the arithmetic
    is line-for-line identical (array expressions, auto-parallelized by numba's
    parallel=True). Governed by the numCPUs_parallelNumba thread setting.
    """
    abstraction_required_industry_M3 = IndustrialDemandMM * MMtoM3
    consumption_required_industry_MM = IndustrialDemandMM * IndustryConsumptiveUseFraction
    consumption_GW_industry_MM = consumption_required_industry_MM * FractionGroundwaterUsed
    consumption_SW_required_industry_MM = consumption_required_industry_MM * FractionSurfaceWaterUseDomLivInd
    abstraction_GW_industry_M3 = FractionGroundwaterUsed * abstraction_required_industry_M3
    abstraction_NC_industry_M3 = FractionNonConventionalWaterUsed * abstraction_required_industry_M3
    abstraction_SW_required_industry_M3 = abstraction_required_industry_M3 - abstraction_GW_industry_M3 - abstraction_NC_industry_M3
    return (abstraction_required_industry_M3, consumption_GW_industry_MM,
            consumption_SW_required_industry_MM, abstraction_GW_industry_M3,
            abstraction_SW_required_industry_M3)


@njit(parallel=True, fastmath=False, cache=True)
def computeEnergyDemand(EnergyDemandMM, EnergyConsumptiveUseFraction, MMtoM3):
    """Per-pixel energy water demand (ENERGY section of waterabstraction.dynamic).

    Numba-parallel port of the original elementwise numpy block; the arithmetic
    is line-for-line identical (array expressions, auto-parallelized by numba's
    parallel=True). Governed by the numCPUs_parallelNumba thread setting.
    All energy abstraction is taken from surface water.
    """
    consumption_required_energy_MM = EnergyDemandMM * EnergyConsumptiveUseFraction
    abstraction_SW_required_energy_M3 = EnergyDemandMM * MMtoM3
    return consumption_required_energy_MM, abstraction_SW_required_energy_M3

def _as_pixel_array(x, template):
    """Return ``x`` as a float64 array matching ``template``'s shape.

    Some bindings (e.g. IrrigationMult or the efficiency maps) can be scalar
    values instead of per-pixel maps; the original numpy code multiplied by
    them directly. Multiplying by a scalar is bit-identical to multiplying by
    a uniform array of the same value, so scalars are broadcast here to keep
    the numba kernels array-only. Arrays are passed through unmodified.
    """
    a = np.asarray(x, dtype=np.float64)
    if a.ndim == 0:
        return np.full(template.shape, float(a), np.float64)
    return a


@njit(parallel=True, fastmath=False, cache=True)
def computeIrrigationDemand(RWS_iveg, potential_transpiration_iveg, W1_iveg, WWP1_iluse,
                            SoilFraction_iveg, isFrozenSoil, IrrigationMult,
                            IrrigationEfficiency, ConveyanceEfficiency, MMtoM3):
    """Per-pixel irrigation water demand (§6.1 of waterabstraction.dynamic).

    Numba-parallel port of the original elementwise numpy block, restricted to
    the Irrigated_prescribed vegetation index (the caller passes the already
    gathered sub-arrays). Arithmetic is line-for-line identical; the Ta update
    round-trip through self.var.Ta / self.var.W1 (float64 in the original) is
    preserved bit-for-bit by the caller, which writes the kernel results back
    into the same float64 arrays before reading them again.
    """
    Ta_iveg = np.minimum(RWS_iveg * potential_transpiration_iveg,
                         W1_iveg - WWP1_iluse)
    for p in prange(Ta_iveg.size):
        if Ta_iveg[p] < 0.0:
            Ta_iveg[p] = 0.0
    demand_irrigation_MM = (potential_transpiration_iveg - Ta_iveg) * SoilFraction_iveg
    consumption_required_irrigation_MM = np.where(isFrozenSoil, 0.0,
                                                  demand_irrigation_MM * IrrigationMult)
    abstraction_required_irrigation_MM = np.where(
        (IrrigationEfficiency * ConveyanceEfficiency) > 0,
        consumption_required_irrigation_MM / (IrrigationEfficiency * ConveyanceEfficiency), 0.0)
    abstraction_required_irrigation_M3 = np.maximum(abstraction_required_irrigation_MM * MMtoM3, 0.0)
    return Ta_iveg, consumption_required_irrigation_MM, abstraction_required_irrigation_MM, \
        abstraction_required_irrigation_M3

@njit(parallel=True, fastmath=False, cache=True)
def computeIrrigationReUsePartition(PotentialIrrigationWaterReUseM3Annual, ActualAccumulatedReUsedWaterM3,
                                    PotentialIrrigationWaterReUseM3Daily, abstraction_required_irrigation_M3,
                                    consumption_required_irrigation_MM, GWfed_fraction_irrigation, MMtoM3):
    """Re-used water partition and SW/GW split of irrigation demand (§6.2-§6.4).

    Numba-parallel port of the original elementwise numpy block; arithmetic is
    line-for-line identical (np.minimum / np.maximum / np.where on contiguous
    float64 arrays). The caller updates the running ActualAccumulatedReUsedWaterM3
    state (per-pixel accumulator reset on the first calendar day) from the
    kernel's reuse output.
    """
    WaterAvailableForReUseM3 = np.minimum(np.maximum(
        PotentialIrrigationWaterReUseM3Annual - ActualAccumulatedReUsedWaterM3, 0.0),
        PotentialIrrigationWaterReUseM3Daily)
    abstraction_Reuse_irrigation_M3 = np.minimum(WaterAvailableForReUseM3, abstraction_required_irrigation_M3)
    fraction_irrigation_SwGw = 1.0 - np.where(abstraction_required_irrigation_M3 > 0,
                                              abstraction_Reuse_irrigation_M3 / abstraction_required_irrigation_M3, 0.0)
    abstraction_SwGw_required_irrigation_M3 = fraction_irrigation_SwGw * abstraction_required_irrigation_M3
    consumption_SwGw_required_irrigation_MM = fraction_irrigation_SwGw * consumption_required_irrigation_MM
    abstraction_GW_required_irrigation_M3 = GWfed_fraction_irrigation * abstraction_SwGw_required_irrigation_M3
    abstraction_SW_required_irrigation_M3 = np.maximum(
        abstraction_SwGw_required_irrigation_M3 - abstraction_GW_required_irrigation_M3, 0.0)
    consumption_GW_required_irrigation_MM = GWfed_fraction_irrigation * consumption_required_irrigation_MM
    consumption_SW_required_irrigation_MM = np.maximum(
        consumption_SwGw_required_irrigation_MM - consumption_GW_required_irrigation_MM, 0.0)
    consumption_GW_actual_irrigation_MM = consumption_GW_required_irrigation_MM
    consumption_GW_actual_irrigation_M3 = consumption_GW_required_irrigation_MM * MMtoM3
    return (WaterAvailableForReUseM3, abstraction_Reuse_irrigation_M3,
            abstraction_SwGw_required_irrigation_M3, abstraction_GW_required_irrigation_M3,
            abstraction_SW_required_irrigation_M3, consumption_GW_required_irrigation_MM,
            consumption_SW_required_irrigation_MM, consumption_GW_actual_irrigation_MM,
            consumption_GW_actual_irrigation_M3, consumption_SwGw_required_irrigation_MM)


@njit(parallel=True, fastmath=False, cache=True)
def computeChannelAbstraction(AreaTotalAvailableWaterFromChannelsM3,
                              areatotal_withdrawal_CH_required_M3, InvNoRoutSteps,
                              PixelAvailableWaterFromChannelsM3):
    """§10.3-§10.4 channel withdrawal against the water-region available water.

    Numba-parallel port of the original elementwise numpy block; arithmetic is
    line-for-line identical. The caller passes AreaTotalAvailableWaterFromChannelsM3
    already gathered with np.take(np.bincount(...), ...) (the regional reduction
    stays in the driver, so the summation order is unchanged) and the
    e-flow-clamped per-pixel available water PixelAvailableWaterFromChannelsM3.
    """
    areatotal_withdrawal_CH_actual_M3 = np.minimum(AreaTotalAvailableWaterFromChannelsM3,
                                                   areatotal_withdrawal_CH_required_M3)
    FractionAbstractedFromChannels = np.where(AreaTotalAvailableWaterFromChannelsM3 > 0,
                                              np.minimum(areatotal_withdrawal_CH_actual_M3 / AreaTotalAvailableWaterFromChannelsM3, 1.0), 0.0)
    withdrawal_CH_actual_M3 = FractionAbstractedFromChannels * PixelAvailableWaterFromChannelsM3
    withdrawal_CH_actual_M3_routStep = withdrawal_CH_actual_M3 * InvNoRoutSteps
    return (AreaTotalAvailableWaterFromChannelsM3, areatotal_withdrawal_CH_actual_M3,
            FractionAbstractedFromChannels, withdrawal_CH_actual_M3,
            withdrawal_CH_actual_M3_routStep)


@njit(parallel=True, fastmath=False, cache=True)
def computeMetFraction(at_actual_M3, at_required_M3):
    """Fraction of the water-region requirement actually met (§12.1/§12.2 pattern).

    Numba-parallel port of the repeated
    ``np.minimum(np.where(required > 0, actual / required, 0.), 1.)`` idiom;
    arithmetic identical, evaluated per pixel.
    """
    return np.minimum(np.where(at_required_M3 > 0, at_actual_M3 / at_required_M3, 0.0), 1.0)


@njit(parallel=True, fastmath=False, cache=True)
def computeMetFractionSW(FractionAbstractedByLakesReservoirs, fraction_met_CH):
    """Fraction of the sector requirement met from lakes/reservoirs + channels (§13).

    Numba-parallel port of the repeated
    ``np.minimum(FractionAbstractedByLakesReservoirs + fraction_met_CH *
    (1 - FractionAbstractedByLakesReservoirs), 1.)`` idiom.
    """
    return np.minimum(FractionAbstractedByLakesReservoirs + fraction_met_CH * (1.0 - FractionAbstractedByLakesReservoirs), 1.0)


@njit(parallel=True, fastmath=False, cache=True)
def replaceNaNWithZero(a):
    """Numba-parallel equivalent of np.where(np.isnan(a), 0, a).

    Bit-identical to the original elementwise numpy expression (NaN test and
    replacement per pixel, no arithmetic).
    """
    out = a.copy()
    for p in prange(out.size):
        if np.isnan(out[p]):
            out[p] = 0.0
    return out


@njit(parallel=True, fastmath=False, cache=True)
def computeGroundwaterAbstractionUpdate(LZ, abstraction_GW_actual_M3, M3toMM,
                                        IrriLossCUM, abstraction_GW_noReturn_M3,
                                        consumption_GW_noReturn_M3, InvNoRoutSteps):
    """Groundwater mass-balance update and return flow (§8.2-§8.3).

    Numba-parallel port of the original elementwise numpy block; arithmetic is
    line-for-line identical. Mutates LZ (lower-zone storage, mm) and IrriLossCUM
    (irrigation loss accounting, m3) in place and returns the per-routing-step
    return flow to the channel, with the original < 1e-18 clamp (which preserves
    NaN, as in the numpy np.where).
    """
    returnflow = np.empty(LZ.size, np.float64)
    for p in prange(LZ.size):
        LZ[p] -= abstraction_GW_actual_M3[p] * M3toMM[p]
        IrriLossCUM[p] += abstraction_GW_actual_M3[p]
        rf = (abstraction_GW_noReturn_M3[p] - consumption_GW_noReturn_M3[p]) * InvNoRoutSteps
        returnflow[p] = 0.0 if rf < 1e-18 else rf
    return returnflow


@njit(parallel=True, fastmath=False, cache=True)
def computeNoReturnSectorMet(fraction_met_SW_noReturn, abstraction_SW_required_energy_M3,
                             abstraction_SW_required_domestic_M3, abstraction_SW_required_livestock_M3,
                             abstraction_SW_required_industry_M3, consumption_required_energy_MM,
                             consumption_GW_domestic_MM, consumption_SW_required_domestic_MM,
                             consumption_GW_livestock_MM, consumption_SW_required_livestock_MM,
                             consumption_GW_industry_MM, consumption_SW_required_industry_MM):
    """§13.2-§14 fan-out of the region-met fraction over the no-return sectors.

    Numba-parallel port of the original elementwise numpy block; arithmetic is
    line-for-line identical (products and sums over contiguous float64 arrays).
    Inputs abstraction_SW_required_*_M3 and consumption_GW/SW_required_*_MM are
    the outputs of the demand kernels above.
    """
    n = fraction_met_SW_noReturn.size
    abstraction_SW_actual_energy_M3 = np.empty(n, np.float64)
    abstraction_SW_actual_domestic_M3 = np.empty(n, np.float64)
    abstraction_SW_actual_livestock_M3 = np.empty(n, np.float64)
    abstraction_SW_actual_industry_M3 = np.empty(n, np.float64)
    consumption_actual_energy_MM = np.empty(n, np.float64)
    consumption_actual_domestic_MM = np.empty(n, np.float64)
    consumption_actual_livestock_MM = np.empty(n, np.float64)
    consumption_actual_industry_MM = np.empty(n, np.float64)
    for p in prange(n):
        f = fraction_met_SW_noReturn[p]
        abstraction_SW_actual_energy_M3[p] = abstraction_SW_required_energy_M3[p] * f
        abstraction_SW_actual_domestic_M3[p] = abstraction_SW_required_domestic_M3[p] * f
        abstraction_SW_actual_livestock_M3[p] = abstraction_SW_required_livestock_M3[p] * f
        abstraction_SW_actual_industry_M3[p] = abstraction_SW_required_industry_M3[p] * f
        consumption_actual_energy_MM[p] = consumption_required_energy_MM[p] * f
        consumption_actual_domestic_MM[p] = consumption_GW_domestic_MM[p] + consumption_SW_required_domestic_MM[p] * f
        consumption_actual_livestock_MM[p] = consumption_GW_livestock_MM[p] + consumption_SW_required_livestock_MM[p] * f
        consumption_actual_industry_MM[p] = consumption_GW_industry_MM[p] + consumption_SW_required_industry_MM[p] * f
    return (abstraction_SW_actual_energy_M3, abstraction_SW_actual_domestic_M3,
            abstraction_SW_actual_livestock_M3, abstraction_SW_actual_industry_M3,
            consumption_actual_energy_MM, consumption_actual_domestic_MM,
            consumption_actual_livestock_MM, consumption_actual_industry_MM)


class waterabstraction(HydroModule):
    """
    # ************************************************************
    # ***** Water abstraction ************************************
    # ************************************************************
    """
    input_files_keys = {'wateruse': ['WUsePercRemain', 'maxNoWateruse', 'GroundwaterBodies', 'FractionGroundwaterUsed',
                                     'FractionNonConventionalWaterUsed', 'FractionLakeReservoirWaterUsed',
                                     'EFlowThreshold', 'WUseRegion', 'IrrigationMult', 'IndustryConsumptiveUseFraction',
                                     'WaterReUseFraction', 'EnergyConsumptiveUseFraction',
                                     'LivestockConsumptiveUseFraction', 'ConveyanceEfficiency',
                                     'LeakageFraction', 'LeakageReductionFraction', 'WaterSavingFraction',
                                     'DomesticConsumptiveUseFraction', 'LeakageWaterLoss',
                                     'DomesticDemandMaps', 'IndustrialDemandMaps', 'LivestockDemandMaps',
                                     'EnergyDemandMaps', 'IrrigationType', 'IrrigationEfficiency', 'IrrigationWaterReUseM3', 'IrrigationWaterReUseNumDays'], 
                        'groundwaterSmooth': ['LZSmoothRange'],
                        'wateruseRegion': ['WUseRegion']}
    module_name = 'WaterAbstraction'

    def __init__(self, waterabstraction_variable):
        self.var = waterabstraction_variable

    # --------------------------------------------------------------------------
    # --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the water abstraction module
        """
        ##############################################################################
        np.seterr(divide='ignore', invalid='ignore')
        ##############################################################################

        # self.testmap=windowaverage(self.var.Elevation,5)
        # self.report(self.testmap,"test.map")

        # ************************************************************
        # ***** WATER USE
        # ************************************************************
        settings = LisSettings.instance()
        option = settings.options
        binding = settings.binding
        maskinfo = MaskInfo.instance()
        if option['wateruse']:
            self.var.WUsePercRemain = loadmap('WUsePercRemain')   ## QUESTION! ## THIS IS ONLY USED IN THE MASTER: it reduces the amount of water that can be abstracted from the rivers. Do we keep this? NOT in EPIC!
            self.var.NoWaterUseSteps = int(loadmap('maxNoWateruse'))
            self.var.GroundwaterBodies = loadmap('GroundwaterBodies')  
            self.var.FractionGroundwaterUsed = np.minimum(
                np.maximum(loadmap('FractionGroundwaterUsed'), maskinfo.in_zero()), 1.0)
            self.var.FractionNonConventionalWaterUsed = loadmap('FractionNonConventionalWaterUsed')
            
            if not option['InitLisflood']:
               self.var.FractionLakeReservoirWaterUsed = loadmap('FractionLakeReservoirWaterUsed')
            else:
               self.var.FractionLakeReservoirWaterUsed = maskinfo.in_zero()  
            self.var.EFlowThreshold = loadmap('EFlowThreshold')
            # EFlowThreshold is map with m3/s discharge, e.g. the 10th percentile discharge of the baseline run

            self.var.WUseRegionC = loadmap('WUseRegion').astype(int)
            self.var.IrrigationMult = loadmap('IrrigationMult')
            
            # ************************************************************
            # ***** water use constant maps ******************************
            # ************************************************************

            self.var.IndustryConsumptiveUseFraction = loadmap('IndustryConsumptiveUseFraction')
            # fraction (0-1)
            ## self.var.WaterReUseFraction = loadmap('WaterReUseFraction')  ##  QUESTION! ## THIS IS ONLY USED IN THE MASTER: it reduces the amount of water that is abstracted for INDUSTRIAL use. Do we keep this? NOT in EPIC! 
            # fraction of water re-used (0-1)
            self.PotentialIrrigationWaterReUseM3Annual = loadmap('IrrigationWaterReUseM3')   
            # M3 per year treated waste water reuse (TEMPORARY)  
            self.PotentialIrrigationWaterReUseM3Daily = self.PotentialIrrigationWaterReUseM3Annual / loadmap('IrrigationWaterReUseNumDays')  
            # maximum M3 per day treated waste water reuse (TEMPORARY) 
            self.ActualAccumulatedReUsedWaterM3 = maskinfo.in_zero()  
            # accumulated treated waste water used so far this year (restarted on January 1st every year) (TEMPORARY) 
            self.var.EnergyConsumptiveUseFraction = loadmap('EnergyConsumptiveUseFraction')
            # fraction (0-1), value depends on cooling technology of power plants
            self.var.LivestockConsumptiveUseFraction = loadmap('LivestockConsumptiveUseFraction')
            # fraction (0-1)
                      
           
           
            leak_abstraction_fraction = np.minimum(np.maximum(loadmap('LeakageFraction') * (1 - loadmap('LeakageReductionFraction')), 0.), 1.)
            # Fraction of domestic (net) demand that is leaked
            self.leak_demand_fraction = leak_abstraction_fraction / (1 - leak_abstraction_fraction)
            self.var.DomesticWaterSavingConstant = np.minimum(np.maximum(1 - loadmap('WaterSavingFraction'), 0.), 1.)                
                               
            # Domestic water saving if in place, changes this value from 1 to a value between 0 and 1, and will reduce demand and abstraction
            # so value = 0.9 if WaterSavingFraction equals 0.1 (10%)
            self.var.DomesticConsumptiveUseFraction = loadmap('DomesticConsumptiveUseFraction')
            # fraction (0-1), typically rather low ~ 0.10
            self.var.LeakageWaterLossFraction = loadmap('LeakageWaterLoss')
            # fraction (0-1), 0=no leakage

            # Initialize water demand. Read from a static map either value or pcraster map or netcdf (single or stack).
            # If reading from NetCDF stack, get time step corresponding to model step.
            # Added management for sub-daily modelling time steps
            # Added possibility to use one single average year to be repeated during the simulation
          
            # initialise xarray readers
            if option['TransientWaterDemandChange']:
                if option['readNetcdfStack']:
                    self.forcings = {}
                    for data in ['DomesticDemandMaps', 'IndustrialDemandMaps', 'LivestockDemandMaps', 'EnergyDemandMaps']:
                        self.forcings[data] = xarray_reader(data, indexer='ffill', climatology=option['useWaterDemandAveYear'])
                else:
                    raise LisfloodError("PCRaster format not supported for the TransientWaterDemandChange option")
            else:
                if option['useWaterDemandAveYear']:
                    raise LisfloodError("TransientWaterDemandChange option must be turned on to use average year water demand (useWaterDemandAveYear)")
                # CM: using information on water demand from NetCDF files, only loaded once in init, not in dynamic
                self.var.DomesticDemandMM = loadmap('DomesticDemandMaps', timestampflag='closest') * self.var.DtDay
                self.var.IndustrialDemandMM = loadmap('IndustrialDemandMaps', timestampflag='closest') * self.var.DtDay
                self.var.LivestockDemandMM = loadmap('LivestockDemandMaps', timestampflag='closest') * self.var.DtDay
                self.var.EnergyDemandMM = loadmap('EnergyDemandMaps', timestampflag='closest') * self.var.DtDay

            if option['groundwaterSmooth']:
                self.var.GroundwaterBodiesPcr = decompress(self.var.GroundwaterBodies)
                self.var.groundwaterCatch = boolean(
                    decompress((self.var.GroundwaterBodies * self.var.Catchments).astype(int)))
                # nominal(scalar(GroundwaterBodies)*scalar(self.var.Catchments));
                # smoothing for groundwater to correct error by using windowtotal, based on groundwater bodies and catchments
                self.var.LZSmoothRange = loadmap('LZSmoothRange')

            if option['wateruseRegion']:
                WUseRegion = nominal(loadmap('WUseRegion', pcr=True))
                pitWuse1 = ifthen(self.var.AtLastPoint != 0, boolean(1))
                pitWuse1b = ifthen(defined(pitWuse1), WUseRegion)
                # use every existing pit in the Ldd and number them by the water regions
                # coastal water regions can have more than one pit per water region

                pitWuseMax = areamaximum(self.var.UpArea, WUseRegion)
                pitWuse2 = ifthen(pitWuseMax == self.var.UpArea, WUseRegion)
                # search outlets in the inland water regions by using the maximum  upstream area as criterium

                # pitWuse3 = downstream(self.var.LddStructuresKinematic, WUseRegion)
                pitWuse3 = downstream(self.var.LddStructuresChan, WUseRegion)
                pitWuse3b = ifthen(pitWuse3 != WUseRegion, WUseRegion)
                # search point where ldd leaves a water region

                pitWuse = cover(pitWuse1b, pitWuse2, pitWuse3b, nominal(0))
                # join all sources of pits

                # LddWaterRegion = lddrepair(ifthenelse(pitWuse == 0, self.var.LddStructuresKinematic, 5))
                LddWaterRegion = lddrepair(ifthenelse(pitWuse == 0, self.var.LddStructuresChan, 5))
                # create a Ldd with pits at every water region outlet
                # this results in a interrupted ldd, so water cannot be transfered to the next water region
                lddC = compressArray(LddWaterRegion)
                inAr = decompress(np.arange(maskinfo.info.mapC[0], dtype="int32"))
                # giving a number to each non missing pixel as id
                self.var.downWRegion = (compressArray(downstream(LddWaterRegion, inAr))).astype(np.int32)
                # each upstream pixel gets the id of the downstream pixel
                self.var.downWRegion[lddC == 5] = maskinfo.info.mapC[0]
                # all pits gets a high number

                # ************************************************************
                # ***** OUTFLOW AND INFLOW POINTS FOR WATER REGIONS **********
                # ************************************************************

                self.var.WaterRegionOutflowPoints = ifthen(pitWuse != 0, boolean(1))
                # outflowpoints to calculate upstream inflow for balances and Water Exploitation Index
                # both inland outflowpoints to downstream subbasin, and coastal outlets

                # WaterRegionInflow1 = boolean(
                #     upstream(self.var.LddStructuresKinematic, cover(scalar(self.var.WaterRegionOutflowPoints), 0)))
                WaterRegionInflow1 = boolean(
                    upstream(self.var.LddStructuresChan, cover(scalar(self.var.WaterRegionOutflowPoints), 0)))
                self.var.WaterRegionInflowPoints = ifthen(WaterRegionInflow1, boolean(1))
                # inflowpoints to calculate upstream inflow for balances and Water Exploitation Index
            else:
                self.var.downWRegion = self.var.downstruct.copy()
                self.var.downWRegion = self.var.downWRegion.astype(np.int32)

            # ************************************************************
            # ***** Initialising cumulative output variables *************
            # ************************************************************

            # These are all needed to compute the cumulative mass balance error         
        
            self.var.wateruseCum = maskinfo.in_zero()   
            # water use cumulated amount
            abstractionCUM = maskinfo.in_zero()  
            IrrigationWaterDemand = maskinfo.in_zero()  
            self.var.IrriLossCUM = maskinfo.in_zero()
            self.var.cumulated_CH_withdrawal = maskinfo.in_zero() 
            # Cumulative irrigation loss [mm]
            # Cumulative abstraction from surface water [mm]

            
            self.var.abstraction_GW_actual_M3 = maskinfo.in_zero()  

            self.var.IrrigationType = loadmap('IrrigationType')  # EPIC: between 0 and 1 (0 = no additional irrigation water; 1 = adding water until fieldcapacity) (unused?)
            self.var.IrrigationEfficiency = loadmap('IrrigationEfficiency')
            self.var.ConveyanceEfficiency = loadmap('ConveyanceEfficiency')
            self.efficiency_irrigation = self.var.IrrigationEfficiency * self.var.ConveyanceEfficiency

            ### Lines 220-237 have been commented in Dec2024: the map FractionGroundwaterUsed is corrected offline to account for the non-Groundwaterbodies. The lines below would introduce a spurious double correction.
            ###self.var.GroundwaterRegionPixels = np.take(
            ####    np.bincount(self.var.WUseRegionC, weights=self.var.GroundwaterBodies),
            ####    self.var.WUseRegionC
            ####)
            ####self.var.AllRegionPixels = np.take(
            ####    np.bincount(self.var.WUseRegionC, weights=self.var.GroundwaterBodies * 0.0 + 1.0),
            ####    self.var.WUseRegionC
            ####)
            ####self.var.RatioGroundWaterUse = self.var.AllRegionPixels / (self.var.GroundwaterRegionPixels + 0.01)
            ####self.var.FractionGroundwaterUsed = np.minimum(
            ####    self.var.FractionGroundwaterUsed * self.var.RatioGroundWaterUse,
            ####    1 - self.var.FractionNonConventionalWaterUsed
            ####)
                       
            ####self.var.FractionGroundwaterUsed[self.var.GroundwaterBodies == 0] = 0 
            #### FractionGroundwaterUsed is a percentage given at national scale
            #### since the water needs to come from the GroundwaterBodies pixels,
            #### the fraction needs correction for the non-Groundwaterbodies; this is done here
            self.GWfed_fraction_irrigation = loadmap("irrigation_groundwater_fraction") if option['cropsEPIC'] else self.var.FractionGroundwaterUsed   
            self.GWfed_fraction_irrigation[self.var.GroundwaterBodies == 0] = 0  
            self.FractionSurfaceWaterUseDomLivInd = np.maximum(np.minimum(1 - self.var.FractionGroundwaterUsed - self.var.FractionNonConventionalWaterUsed, 1), 0)  
            
            self.var.EFlowIndicator = maskinfo.in_zero()
            self.var.ReservoirAbstractionM3 = maskinfo.in_zero() 
            self.var.AreaTotalAvailableWaterFromChannelsM3 = maskinfo.in_zero()
            self.var.LakeAbstractionM3 = maskinfo.in_zero()
            self.var.FractionAbstractedFromChannels = maskinfo.in_zero()
            self.var.areatotal_abstraction_SW_actual_irrigation_M3 = maskinfo.in_zero()
            self.var.areatotal_withdrawal_SW_actual_M3 = maskinfo.in_zero()

            #### Prepare output file to store info on potential issue for Paddy Rice Water Abstraction
            if option.get('repPaddyRiceDebug') is True:
                self.debug_paddyrice_filename = os.path.join(settings.output_dir,f"debug_paddyrice.csv")
                try:
                    if os.path.exists(self.debug_paddyrice_filename):
                        os.remove(self.debug_paddyrice_filename)
                except IOError:
                    print("Error accessing file {0}".format(self.debug_paddyrice_filename))
             

    def dynamic(self):
        """ dynamic part of the water use module
            init water use before sub step routing
        """
        ##############################################################################
        np.seterr(divide='ignore', invalid='ignore')
        ##############################################################################
        settings = LisSettings.instance()
        option = settings.options
        binding = settings.binding
        maskinfo = MaskInfo.instance()
        if option['wateruse']:
            # ************************************************************
            # ***** READ WATER DEMAND DATA *****************************
            # ************************************************************

            # if transient, get step from water demand forcings, else use value in init
            if option['TransientWaterDemandChange']:
                if option['readNetcdfStack']:
                    # Read using xarray reader
                    step = self.var.currentTimeStep() - self.var.firstTimeStep()
                    self.var.DomesticDemandMM = self.forcings['DomesticDemandMaps'][step] * self.var.DtDay
                    self.var.IndustrialDemandMM = self.forcings['IndustrialDemandMaps'][step] * self.var.DtDay
                    self.var.LivestockDemandMM = self.forcings['LivestockDemandMaps'][step] * self.var.DtDay
                    self.var.EnergyDemandMM = self.forcings['EnergyDemandMaps'][step] * self.var.DtDay
                else:
                    raise LisfloodError("PCRaster format not supported for the TransientWaterDemandChange option")


            # ************************************************************
            # ***** LIVESTOCK ********************************************
            # ************************************************************

            (consumption_GW_livestock_MM, consumption_SW_required_livestock_MM,
             abstraction_required_livestock_M3, abstraction_GW_livestock_M3,
             abstraction_SW_required_livestock_M3) = computeLivestockDemand(
                self.var.LivestockDemandMM, self.var.LivestockConsumptiveUseFraction,
                self.var.FractionGroundwaterUsed, self.FractionSurfaceWaterUseDomLivInd,
                self.var.FractionNonConventionalWaterUsed, self.var.MMtoM3)

            # ************************************************************
            # ***** DOMESTIC *********************************************
            # ************************************************************

            (abstraction_required_domestic_M3, consumption_GW_domestic_MM,
             consumption_SW_required_domestic_MM, abstraction_GW_domestic_M3,
             abstraction_SW_required_domestic_M3) = computeDomesticDemand(
                self.var.DomesticDemandMM, self.var.DomesticWaterSavingConstant, self.leak_demand_fraction,
                self.var.DomesticConsumptiveUseFraction, self.var.FractionGroundwaterUsed,
                self.FractionSurfaceWaterUseDomLivInd, self.var.FractionNonConventionalWaterUsed, self.var.MMtoM3)

            # ************************************************************
            # ***** INDUSTRY *********************************************
            # ************************************************************

            # self.var.IndustrialAbstractionMM = self.var.IndustrialDemandMM * (1 - self.var.WaterReUseFraction)
            # self.var.IndustrialConsumptiveUseMM = self.var.IndustrialAbstractionMM * self.var.IndustryConsumptiveUseFraction  ## QUESTION ABOVE ###
            # Industrial Water Demand (mm per day) ## QUESTION ABOVE ###
            # WaterReUseFraction: Fraction of water re-used in industry (e.g. 50% = 0.5 = half of the water is re-used, used twice (baseline=0, maximum=1) ## QUESTION ABOVE ###
            (abstraction_required_industry_M3, consumption_GW_industry_MM,
             consumption_SW_required_industry_MM, abstraction_GW_industry_M3,
             abstraction_SW_required_industry_M3) = computeIndustryDemand(
                self.var.IndustrialDemandMM, self.var.IndustryConsumptiveUseFraction, self.var.FractionGroundwaterUsed,
                self.FractionSurfaceWaterUseDomLivInd, self.var.FractionNonConventionalWaterUsed, self.var.MMtoM3)
            
            # ************************************************************
            # ***** ENERGY ***********************************************
            # ************************************************************
            # EnergyConsumptiveUseMM is the amount that evaporates etc
            consumption_required_energy_MM, abstraction_SW_required_energy_M3 = computeEnergyDemand(
                self.var.EnergyDemandMM, self.var.EnergyConsumptiveUseFraction, self.var.MMtoM3)
            # all taken from surface water

            # ************************************************************
            # ***** IRRIGATION *******************************************
            # ************************************************************

            if option["cropsEPIC"] and option["allIrrigIsEPIC"]:  
                consumption_required_irrigation_MM = maskinfo.in_zero() 
                self.var.abstraction_required_irrigation_M3 = maskinfo.in_zero()  
            else: # irrigation demand = transpiration deficit multiplied by anti-salinity factor   
                irr_pre = "Irrigated_prescribed" # It applies only to prescribed irrigation fraction (EPIC simulates specific irrigated crops, if any) 
                ivegIrrigatedPrescribed, iluseIrrigatedPrescribed, _ = self.var.get_landuse_and_indexes_from_vegetation_GLOBAL(irr_pre)
            
                # Per-pixel irrigation demand on the Irrigated_prescribed vegetation fraction (numba-parallel)
                (Ta_iveg, consumption_required_irrigation_MM,
                 self.var.abstraction_required_irrigation_MM,
                 self.var.abstraction_required_irrigation_M3) = computeIrrigationDemand(
                    self.var.RWS.values[ivegIrrigatedPrescribed],
                    self.var.potential_transpiration.values[ivegIrrigatedPrescribed],
                    self.var.W1.values[ivegIrrigatedPrescribed],
                    self.var.WWP1.values[iluseIrrigatedPrescribed],
                    self.var.SoilFraction.values[ivegIrrigatedPrescribed],
                    self.var.isFrozenSoil,
                    _as_pixel_array(self.var.IrrigationMult, self.var.RWS.values[ivegIrrigatedPrescribed]),
                    _as_pixel_array(self.var.IrrigationEfficiency, self.var.RWS.values[ivegIrrigatedPrescribed]),
                    _as_pixel_array(self.var.ConveyanceEfficiency, self.var.RWS.values[ivegIrrigatedPrescribed]),
                    self.var.MMtoM3)
                # Ta update: write the clamped value back; the demand above was
                # already computed from this same value inside the kernel, and
                # downstream readers (soil, §15.2) see it exactly as before
                self.var.Ta.values[ivegIrrigatedPrescribed] = Ta_iveg
                if option["cropsEPIC"]: # Add pixel-averaged EPIC gross irrigation requirement to LISFLOOD (perscribed_irrigation fraction) irrigation demand  
                     consumption_required_irrigation_MM += (self.var.crop_module.NIR_mm + self.var.crop_module.irrigation_losses_atmosphere).values  
                     self.var.abstraction_required_irrigation_M3 += self.var.crop_module.GIR_m3.values # [mm]    
            # 6.2 Amount of treated wastewater used for irrigation
            if self.var.CalendarDay == 1:  
                 self.ActualAccumulatedReUsedWaterM3 = maskinfo.in_zero()  
            # 6.2-6.4 Re-used water partition and SW/GW split of the irrigation demand (numba-parallel)
            (WaterAvailableForReUseM3, self.var.abstraction_Reuse_irrigation_M3,
             abstraction_SwGw_required_irrigation_M3, abstraction_GW_required_irrigation_M3,
             abstraction_SW_required_irrigation_M3, consumption_GW_required_irrigation_MM,
             consumption_SW_required_irrigation_MM, consumption_GW_actual_irrigation_MM,
             consumption_GW_actual_irrigation_M3, consumption_SwGw_required_irrigation_MM) = computeIrrigationReUsePartition(
                self.PotentialIrrigationWaterReUseM3Annual, self.ActualAccumulatedReUsedWaterM3,
                self.PotentialIrrigationWaterReUseM3Daily, self.var.abstraction_required_irrigation_M3,
                consumption_required_irrigation_MM, self.GWfed_fraction_irrigation, self.var.MMtoM3)
            self.ActualAccumulatedReUsedWaterM3 += self.var.abstraction_Reuse_irrigation_M3 # added to the accumulated annual reuse  

            # 6.4 Regulation of groundwater abstraction for irrigation (if crop module and option are active)
            if option["cropsEPIC"] and option['regulate_GW_irrigation_abstraction']:
                 abstraction_GW_actual_irrigation_M3, frac_GW_irr = self.var.crop_module.irrigation_module.GW_abstraction_rule.regulateAbstraction(abstraction_GW_required_irrigation_M3)
                 consumption_GW_actual_irrigation_MM = consumption_GW_required_irrigation_MM * frac_GW_irr
            else:
                abstraction_GW_actual_irrigation_M3 = abstraction_GW_required_irrigation_M3
                consumption_GW_actual_irrigation_MM = consumption_GW_required_irrigation_MM  
                consumption_GW_actual_irrigation_M3 = consumption_GW_required_irrigation_MM * self.var.MMtoM3
                
                
            # ***********************************************************************
            # 7. Aggregate required abstraction, consumption, and surface water withdrawal
            # ***********************************************************************          
            # 7.1 Sum of required abstractions for WEI-D and WEI-A calculations
            self.var.abstraction_allSources_required_M3 = abstraction_required_domestic_M3 + abstraction_required_livestock_M3 + abstraction_required_industry_M3 + abstraction_SW_required_energy_M3 + self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3 + self.var.abstraction_required_irrigation_M3    
            abstraction_GW_noReturn_M3 = abstraction_GW_domestic_M3 + abstraction_GW_livestock_M3 + abstraction_GW_industry_M3  
            self.var.abstraction_SW_required_M3 = abstraction_SW_required_domestic_M3 + abstraction_SW_required_livestock_M3 +abstraction_SW_required_industry_M3 + abstraction_SW_required_energy_M3 + abstraction_SW_required_irrigation_M3 + self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3  
            self.var.abstraction_SwGw_required_M3 = self.var.abstraction_SW_required_M3 + abstraction_GW_required_irrigation_M3 + abstraction_GW_noReturn_M3  
            # 7.2 Total required consumption from surface water (SW) and groundwater (GW)
            consumption_GW_noReturn_M3 = (consumption_GW_domestic_MM + consumption_GW_livestock_MM + consumption_GW_industry_MM) * self.var.MMtoM3 
            consumption_SW_required_noReturn_M3 = (consumption_SW_required_domestic_MM + consumption_SW_required_livestock_MM + consumption_SW_required_industry_MM +consumption_required_energy_MM) * self.var.MMtoM3 
            self.var.consumption_SwGw_required_M3 = (consumption_GW_required_irrigation_MM + consumption_SW_required_irrigation_MM) * self.var.MMtoM3 +self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3 + consumption_GW_noReturn_M3 + consumption_SW_required_noReturn_M3 
            # 7.3 Withdrawal (abstraction minus instanteneous return flow) required from surface water bodies
            withdrawal_SW_required = consumption_SW_required_noReturn_M3 + abstraction_SW_required_irrigation_M3 + self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3  
            areatotal_withdrawal_SW_required = np.take(np.bincount(self.var.WUseRegionC, weights=withdrawal_SW_required), self.var.WUseRegionC) 
            is_SW_withdrawal_required_WUR = areatotal_withdrawal_SW_required > 0  
            
            # ***********************************************************************
            # 8. Groundwater (GW) abstraction
            # ***********************************************************************
            # 8.1 Actual abstraction
            # Dec 2024: the current code does not allow horizontal flow in the groundwater domain, meaning that there is no replenishing from neighboring pixels. Furthermore, LZ can be inefinitely negative. These feature can lead to spurious values of return flow and to excessive depletion of some groundwater pixels. In order to diminish these issues, as a temporary solution, the line below impose the abstraction of the consumptive use only.
            abstraction_GW_noReturn_M3 = consumption_GW_noReturn_M3
            self.var.abstraction_GW_actual_M3 = abstraction_GW_noReturn_M3 + abstraction_GW_actual_irrigation_M3  
            # 8.2-8.3 Groundwater lower zone mass balance update and return flow to channel
            # (numba-parallel, updates LZ and IrriLossCUM in place; identical arithmetic and
            # the same < 1e-18 clamp, which preserves NaN values exactly like the np.where)
            self.var.returnflow_GwAbs2Channel_M3_routStep = computeGroundwaterAbstractionUpdate(
                self.var.LZ, self.var.abstraction_GW_actual_M3, self.var.M3toMM,
                self.var.IrriLossCUM, abstraction_GW_noReturn_M3, consumption_GW_noReturn_M3,
                self.var.InvNoRoutSteps) 

            # ***********************************************************************
            # ***** ABSTRACTION SUPPLIED BY NONCONVENTIONAL SOURCES (DESALINATION) **
            # ***********************************************************************
            #### fix or delete ## self.var.AbstratctionNonConventionalWaterM3 = DomAbstractionFromNonConventionalWaterM3 + LivestockAbstractionFromNonConventionalWaterM3 + IndustrialAbstractionFromNonConventionalWaterM3 # only for reporting

            # ************************************************************
            # 9. Lakes and reservoirs abstraction
            # ************************************************************
            # 9.1 Max abstractable volumes from lakes and reservoirs: pixel values and integral over water use regions 
            if option['simulateReservoirs'] and not(option['InitLisflood']):
                PotentialAbstractionFromReservoirsM3 = np.minimum(0.02 * self.var.ReservoirStorageM3,
                                                                  0.01 * self.var.TotalReservoirStorageM3C) * self.var.DtDay  #  self.var.DtDay is required when DtSec is not 86400
                PotentialAbstractionFromReservoirsM3 = replaceNaNWithZero(PotentialAbstractionFromReservoirsM3)
            else:
                PotentialAbstractionFromReservoirsM3 = maskinfo.in_zero()

            if option['simulateLakes'] and not(option['InitLisflood']):
                PotentialAbstractionFromLakesM3 = 0.10 * self.var.LakeStorageM3 * self.var.DtDay #  self.var.DtDay is required when DtSec is not 86400
                PotentialAbstractionFromLakesM3 = replaceNaNWithZero(PotentialAbstractionFromLakesM3)
            else:
                PotentialAbstractionFromLakesM3 = maskinfo.in_zero()

            if option['simulateReservoirs'] or option['simulateLakes'] and not(option['InitLisflood']):
                PotentialAbstractionFromLakesAndReservoirsM3 = PotentialAbstractionFromLakesM3 + PotentialAbstractionFromReservoirsM3
                # potential total m3 that can be extracted from all lakes and reservoirs in a pixel
            else:
                PotentialAbstractionFromLakesAndReservoirsM3 = maskinfo.in_zero()

            
            AreatotalPotentialAbstractionFromLakesAndReservoirsM3 = np.take(
                np.bincount(self.var.WUseRegionC, weights=PotentialAbstractionFromLakesAndReservoirsM3),
                self.var.WUseRegionC)
            # 9.2 Water regions' required and actual abstraction from lakes (Lak) and reservoirs (Res)
            areatotal_withdrawal_LakRes_required_M3 = self.var.FractionLakeReservoirWaterUsed * areatotal_withdrawal_SW_required
            
            #print('this areatotal_withdrawal_LakRes_required_M3')
            #print(np.sum(areatotal_withdrawal_LakRes_required_M3))
            # total amount of m3 abstracted from all lakes and reservoirs in the water regions
            self.var.areatotal_withdrawal_LakRes_actual_M3 = np.minimum(areatotal_withdrawal_LakRes_required_M3, AreatotalPotentialAbstractionFromLakesAndReservoirsM3)
            #print(' self.var.areatotal_withdrawal_LakRes_actual_M3')
            #print(np.sum( self.var.areatotal_withdrawal_LakRes_actual_M3))
            FractionAbstractedByLakesReservoirs = np.where(is_SW_withdrawal_required_WUR, self.var.areatotal_withdrawal_LakRes_actual_M3 / areatotal_withdrawal_SW_required,maskinfo.in_zero())
            # 9.3 Distribute actual abstractions among lakes and reservoirs inside each water region
            FractionLakesReservoirsEmptying = np.where(AreatotalPotentialAbstractionFromLakesAndReservoirsM3 > 0,
                                                   self.var.areatotal_withdrawal_LakRes_actual_M3 / AreatotalPotentialAbstractionFromLakesAndReservoirsM3, maskinfo.in_zero())
            # 9.4 Update the storages of lakes and reservoirs
            self.var.LakeAbstractionM3 = PotentialAbstractionFromLakesM3 * FractionLakesReservoirsEmptying
            if option['simulateLakes'] and not(option['InitLisflood']):
                self.var.LakeStorageM3 = self.var.LakeStorageM3 - self.var.LakeAbstractionM3             
            self.var.ReservoirAbstractionM3 = PotentialAbstractionFromReservoirsM3 * FractionLakesReservoirsEmptying
            if option['simulateReservoirs'] and not(option['InitLisflood']):          
                self.var.ReservoirStorageM3 = self.var.ReservoirStorageM3 - self.var.ReservoirAbstractionM3
            # subtract abstracted water from lakes and reservoir storage
 
 
            # ************************************************************
            # 10. Channel withdrawal
            # ************************************************************                              
            # ************************************************************
            # ***** Abstraction from channels ****************************
            # ***** average abstraction taken from entire waterregion ****
            # ***** limited by available channel water and e-flow minimum*
            # ************************************************************
            # 10.1 Withdrawal required from channels (CH)
            areatotal_withdrawal_CH_required_M3 = np.maximum(areatotal_withdrawal_SW_required - self.var.areatotal_withdrawal_LakRes_actual_M3, 0.)
            # 10.2 Max abstractable volumes from channels, accounting for e-flow constraint

            if (not (option['InitLisflood'])) and (option['SplitRouting']):
                PixelAvailableWaterFromChannelsM3 = np.maximum(
                self.var.ChanM3Kin - self.var.EFlowThreshold * self.var.DtSec, maskinfo.in_zero()) ### QUESTION! # * (1 - self.var.WUsePercRemain) THIS BIT IS COMMENTED FOR CONSISTENCY WITH EPIC, UNCOMMENT BEFORE THE FINAL MERGE
            # amount of water in bankful (first line of routing)
            else:
                PixelAvailableWaterFromChannelsM3 = np.maximum(
                    self.var.ChanM3 - self.var.EFlowThreshold * self.var.DtSec,maskinfo.in_zero())  ### QUESTION! # * (1 - self.var.WUsePercRemain) THIS BIT IS COMMENTED FOR CONSISTENCY WITH EPIC, UNCOMMENT BEFORE THE FINAL MERGE
                # using total water storage in river channel

            self.var.AreaTotalAvailableWaterFromChannelsM3 = np.maximum(
                np.take(np.bincount(self.var.WUseRegionC, weights=PixelAvailableWaterFromChannelsM3),
                        self.var.WUseRegionC),maskinfo.in_zero())
            # 10.2-10.4 Actual channel withdrawal against the water-region available water
            # (numba-parallel; the regional np.bincount reduction stays in the driver so
            # every regional summation keeps its original order)
            (self.var.AreaTotalAvailableWaterFromChannelsM3,
             self.var.areatotal_withdrawal_CH_actual_M3,
             self.var.FractionAbstractedFromChannels,
             self.var.withdrawal_CH_actual_M3,
             self.var.withdrawal_CH_actual_M3_routStep) = computeChannelAbstraction(
                self.var.AreaTotalAvailableWaterFromChannelsM3,
                areatotal_withdrawal_CH_required_M3, self.var.InvNoRoutSteps,
                PixelAvailableWaterFromChannelsM3)  
            self.var.withdrawal_CH_actual_Region_M3 = np.take(np.bincount(self.var.WUseRegionC, weights=self.var.withdrawal_CH_actual_M3),self.var.WUseRegionC)  ## QUESTION! ## ONLY FOR REPORTING?
            
            self.var.wateruseCum += self.var.withdrawal_CH_actual_M3 # summing up for water balance calculation

            # 10.5 Surface water shortage (that from lakes/reservoirs is transferred to the required abstraction from channels)
            self.var.areatotal_shortage_SW_M3 = np.maximum(areatotal_withdrawal_CH_required_M3 - self.var.areatotal_withdrawal_CH_actual_M3, 0.)        ### STEF: correct syntax AreatotalIrrigationShortageM3     
            # Allocation rule in case of water shortage: Domestic ->  Energy -> Livestock -> Industry -> Irrigation

          
            # ************************************************************
            # 11. Total actual abstractions from surface water bodies
            # ************************************************************
            self.var.withdrawal_SW_actual_M3 = self.var.withdrawal_CH_actual_M3 + self.var.LakeAbstractionM3 + self.var.ReservoirAbstractionM3
            self.var.areatotal_withdrawal_SW_actual_M3 = np.take(np.bincount(self.var.WUseRegionC, weights=self.var.withdrawal_SW_actual_M3), self.var.WUseRegionC)
            
            # ************************************************************
            # 12. Channel water allocation handling scarcity  
            # ************************************************************
            # 12.1 In regions with water shortage, reduce irrigation first (CHECK: allocation to perscribed paddy rice is not reduced)
            abstraction_CH_required_irrigation_M3 = abstraction_SW_required_irrigation_M3 * (1 - FractionAbstractedByLakesReservoirs)                      
            areatotal_abstraction_CH_required_irrigation_M3 = np.take(np.bincount(self.var.WUseRegionC, weights= abstraction_CH_required_irrigation_M3), self.var.WUseRegionC)
            irrabs_minus_shortage_ATCHM3 = areatotal_abstraction_CH_required_irrigation_M3 - self.var.areatotal_shortage_SW_M3
            areatotal_abstraction_CH_actual_irrigation_M3 = np.maximum(irrabs_minus_shortage_ATCHM3, 0.)
            fraction_met_CH_irrigation = computeMetFraction(areatotal_abstraction_CH_actual_irrigation_M3,
                                                            areatotal_abstraction_CH_required_irrigation_M3)
            abstraction_CH_actual_irrigation_M3 = abstraction_CH_required_irrigation_M3 * fraction_met_CH_irrigation
            # 12.2 Actual channel abstractions for the sectors without return flows (ene, dom, liv, ind), accounting for shortage where needed
            withdrawal_CH_required_noReturn_M3 = consumption_SW_required_noReturn_M3 * (1 - FractionAbstractedByLakesReservoirs)
            areatotal_withdrawal_CH_required_noReturn_M3 = np.take(np.bincount(self.var.WUseRegionC, weights=withdrawal_CH_required_noReturn_M3), self.var.WUseRegionC)
            areatotal_shortage_CH_beyondIrrigation_M3 = np.maximum(-irrabs_minus_shortage_ATCHM3, 0.)
            areatotal_withdrawal_CH_actual_noReturn_M3 = np.maximum(areatotal_withdrawal_CH_required_noReturn_M3 - areatotal_shortage_CH_beyondIrrigation_M3, 0.)
            fraction_met_CH_noReturn = computeMetFraction(areatotal_withdrawal_CH_actual_noReturn_M3,
                                                          areatotal_withdrawal_CH_required_noReturn_M3)
            ## TEST
            #aux = (self.var.abstraction_GW_actual_M3.mean(), self.var.LakeAbstractionM3.mean(), self.var.ReservoirAbstractionM3.mean(),
            #       self.var.withdrawal_CH_actual_M3.mean())
            #print('gw: {}, lak: {}, res: {}, chan: {}, tot: {}'.format(*(aux + (sum(aux), ))))
            # 12.4 Bookkeeping for over-all water balance, and repwateruseGauges and repwateruseSites
            self.var.cumulated_CH_withdrawal += self.var.withdrawal_CH_actual_M3 # bookkeeping for over-all water balance
            if (option['repwateruseGauges']) or (option['repwateruseSites']):
                if option['useEarthkitHydro'] and earthkit_available():
                    # the shared bridge cache already keys the network on the
                    # Ldd, so no per-module cache is needed
                    from ..global_modules.earthkit_network import get_earthkit_network
                    net = get_earthkit_network(pcr2numpy(self.var.Ldd, 0))
                    self.var.WUseSumM3 = ek_upstream_sum(
                        net,
                        np.asarray(self.var.withdrawal_CH_actual_M3, dtype=np.float64) * self.var.InvDtSec)
                else:
                    self.var.WUseSumM3 = compressArray(accuflux(self.var.Ldd, decompress(self.var.withdrawal_CH_actual_M3)*self.var.InvDtSec))
                
            # ********************************************************************************************
            # 13. Actual surface water abstractions (except prescribed paddy rice)
            # ********************************************************************************************
            # 13.1 Irrigation
            abstraction_SW_actual_irrigation_M3 = abstraction_SW_required_irrigation_M3 * FractionAbstractedByLakesReservoirs + abstraction_CH_actual_irrigation_M3
            self.var.areatotal_abstraction_SW_actual_irrigation_M3 = np.take(np.bincount(self.var.WUseRegionC, weights=abstraction_SW_actual_irrigation_M3), self.var.WUseRegionC)
            fraction_met_SW_irrigation = computeMetFractionSW(FractionAbstractedByLakesReservoirs, fraction_met_CH_irrigation)
            # 13.2 Other uses for which return flows are not simulated (numba-parallel fan-out)
            fraction_met_SW_noReturn = computeMetFractionSW(FractionAbstractedByLakesReservoirs, fraction_met_CH_noReturn)
            (abstraction_SW_actual_energy_M3, abstraction_SW_actual_domestic_M3,
             abstraction_SW_actual_livestock_M3, abstraction_SW_actual_industry_M3,
             consumption_actual_energy_MM, consumption_actual_domestic_MM,
             consumption_actual_livestock_MM, consumption_actual_industry_MM) = computeNoReturnSectorMet(
                fraction_met_SW_noReturn,
                abstraction_SW_required_energy_M3, abstraction_SW_required_domestic_M3,
                abstraction_SW_required_livestock_M3, abstraction_SW_required_industry_M3,
                consumption_required_energy_MM, consumption_GW_domestic_MM, consumption_SW_required_domestic_MM,
                consumption_GW_livestock_MM, consumption_SW_required_livestock_MM,
                consumption_GW_industry_MM, consumption_SW_required_industry_MM)
            
            # ********************************************************************************************
            # 14. Actual consumptions from surface water and groundwater bodies (for WeiC, WeiP)
            # ********************************************************************************************
            self.var.consumption_actual_irrigation_MM = consumption_GW_actual_irrigation_MM + consumption_SW_required_irrigation_MM * fraction_met_SW_irrigation
            
            self.var.consumption_SwGw_actual_M3 = (self.var.consumption_actual_irrigation_MM + consumption_actual_energy_MM + consumption_actual_domestic_MM +\
                                               consumption_actual_livestock_MM + consumption_actual_industry_MM) * self.var.MMtoM3 +\
                                              self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3
                                              
            # ********************************************************************************************
            # 15. Apply irrigation to have interactions with soil/crops
            # ********************************************************************************************
            # 15.1 Apply irrigation in the interactive crop module
            self.var.abstraction_SwGw_actual_irrigation_M3 = abstraction_SW_actual_irrigation_M3 + abstraction_GW_actual_irrigation_M3
            if option["cropsEPIC"]:  # EPIC irrigation scheme: irrigation application on EPIC-simulated irrigated crops.
                irrigation_withdrawal_EPIC = self.var.crop_module.dynamic_irrigation_application() # [m3]
            else:
                irrigation_withdrawal_EPIC = 0
            # 15.2 Apply irrigation on LISFLOOD Irrigated_prescribed fraction
            # updating soil in loop3=irrigation
            if not (option["cropsEPIC"] and option["allIrrigIsEPIC"]):          
                irrigation_for_prescribed = np.maximum(self.var.abstraction_SwGw_actual_irrigation_M3 - irrigation_withdrawal_EPIC, 0) 
                # real irrigation is percentage of avail/demand for waterregion * old surface + old groundwater abstraction           
                IrrigationWaterDemand = irrigation_for_prescribed*self.var.M3toMM
                IrrigationWaterDemand = np.where(self.var.SoilFraction.values[ivegIrrigatedPrescribed] > 0, IrrigationWaterDemand / self.var.SoilFraction.values[ivegIrrigatedPrescribed], 0)
                # updating soil moisture of LISFLOOD on Irrigated_prescribed fraction
                Wold = self.var.W1.values[ivegIrrigatedPrescribed].copy()
                # if irrigated soil is less than Pf3 then fill up to Pf3 (if there is water demand)
                # if more than Pf3 the additional water is transpirated
                # there is no water demand if the soil is frozen                  
                IrrigationDemandW1b = np.maximum(IrrigationWaterDemand - np.maximum(self.var.WFilla - self.var.W1a.values[ivegIrrigatedPrescribed], 0), 0)
                self.var.W1a.values[ivegIrrigatedPrescribed] = np.where(self.var.W1a.values[ivegIrrigatedPrescribed] >= self.var.WFilla, self.var.W1a.values[ivegIrrigatedPrescribed],
                                                 np.minimum(self.var.WFilla, self.var.W1a.values[ivegIrrigatedPrescribed] + IrrigationWaterDemand))
                self.var.W1b.values[ivegIrrigatedPrescribed] = np.where(self.var.W1b.values[ivegIrrigatedPrescribed] >= self.var.WFillb, self.var.W1b.values[ivegIrrigatedPrescribed],
                                                     np.minimum(self.var.WFillb, self.var.W1b.values[ivegIrrigatedPrescribed] + IrrigationDemandW1b))
                self.var.W1.values[ivegIrrigatedPrescribed] = self.var.W1a.values[ivegIrrigatedPrescribed] + self.var.W1b.values[ivegIrrigatedPrescribed]            
                Wdiff = self.var.W1.values[ivegIrrigatedPrescribed] - Wold              
                # Added to TA but also
                # for mass balance calculate the loss of irrigation water
                # AdR: irrigation demand added to W1 and Ta; so assumption here that soil moisture stays the same
                # we could also abstract more water equivalent to satisfy Ta and bring soil moisture to pF2 or so, for later consideration#
                # self.var.Ta[2] = np.where(self.var.FrostIndex > self.var.FrostIndexThreshold, maskinfo.in_zero(), self.var.Ta[2])
                # transpiration is 0 when soil is frozen
                self.var.Ta.values[ivegIrrigatedPrescribed] =  self.var.Ta.values[ivegIrrigatedPrescribed] + IrrigationWaterDemand - Wdiff          
                self.var.IrriLossCUM += irrigation_for_prescribed * self.efficiency_irrigation - Wdiff * self.var.MMtoM3 * self.var.SoilFraction.values[ivegIrrigatedPrescribed]
                ##### STEF: QUESTION!!! # MASTER # self.var.IrriLossCUM = self.var.IrriLossCUM - self.var.IrrigationWaterAbstractionM3 * self.var.IrrigationEfficiency * self.var.ConveyanceEfficiency - Wdiff * self.var.MMtoM3 * self.var.IrrigationFraction  ### I THINK THAT EPIC IS CORRECT, MASTER IS WRONG!
                
            # ************************************************************
            # 16. Smooth lower zone with correction
            # ************************************************************
            if option['groundwaterSmooth']:
#                # TEST - START
#                from pylab import *
#                is_aqui = self.var.GroundwaterBodies.astype(bool)
#                aquifer_mask = np.zeros(maskinfo['shape'], bool)
#                aquifer_mask[tuple([ix[is_aqui] for ix in np.where(~maskinfo['mask'])])] = True
#                neighbours_aquifer, num_neighs = neighbours4GWsmooth(aquifer_mask, int(self.var.LZSmoothRange) / 2)
#                LZ_smoothed = self.var.LZ.copy()
#                LZ_smoothed[is_aqui] = smoothLZ(LZ_smoothed[is_aqui], neighbours_aquifer, num_neighs, .1)
#                # TEST - END
                LZPcr = decompress(self.var.LZ)
                Range=self.var.LZSmoothRange*celllength()
                LZTemp1 = ifthen(self.var.GroundwaterBodiesPcr == 1,LZPcr)
                LZTemp2 = ifthen(self.var.GroundwaterBodiesPcr == 1,windowtotal(LZTemp1,Range))
                LZTemp3 = windowtotal(LZTemp1*0+1, Range)
                LZSmooth = ifthenelse(LZTemp3 == 0,0.0,LZTemp2/LZTemp3)
                LZPcr = ifthenelse(self.var.GroundwaterBodiesPcr == 0,LZPcr,0.9*LZPcr+0.1*LZSmooth)
                diffCorr=0.1*areaaverage(LZSmooth-LZTemp1, self.var.groundwaterCatch)
                # error of 0.1  LZSmooth operation (same factor of 0.1 as above)
                LZPcr -= cover(diffCorr,0)
                # correction of LZ by the average error from smoothing operation
                self.var.LZ = compressArray(LZPcr)
#                    # TEST - START
#                    print('\n{}\n'.format( np.absolute(LZ_smoothed-self.var.LZ).max()))
#                    if np.absolute(LZ_smoothed-self.var.LZ).max() > 1e-3:
#                    import ipdb; ipdb.set_trace()
#                    # TEST - END

            # ************************************************************
            # 17. Monthly accounting of water use terms by region  
            # ************************************************************
            if option['repWaterUse'] and option['wateruse']:
                prescribed_paddy_rice_abs_mm = self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3 * self.var.M3toMM
                # Required consumptions (from surface water and groundwater) by sector, including actual figure for irrigation (month, region)
                self.var.consumption_required_domestic_MM_month += (consumption_SW_required_domestic_MM + consumption_GW_domestic_MM)
                self.var.consumption_required_energy_MM_month += consumption_required_energy_MM
                self.var.consumption_required_industry_MM_month += consumption_SW_required_industry_MM + consumption_GW_industry_MM
                self.var.consumption_required_livestock_MM_month += consumption_SW_required_livestock_MM + consumption_GW_livestock_MM
                self.var.consumption_required_irrigation_MM_month += consumption_SwGw_required_irrigation_MM + prescribed_paddy_rice_abs_mm
                self.var.consumption_actual_irrigation_MM_month += self.var.consumption_actual_irrigation_MM + prescribed_paddy_rice_abs_mm
                # Irrigation abstraction (month, region)
                self.var.abstraction_allSources_required_irrigation_M3Month += self.var.abstraction_required_irrigation_M3 +self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3
                self.var.abstraction_allSources_actual_irrigation_M3Month += self.var.abstraction_SwGw_actual_irrigation_M3 +self.var.abstraction_Reuse_irrigation_M3 +self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3
                self.var.abstraction_SwGw_required_irrigation_M3Month += abstraction_SwGw_required_irrigation_M3 +self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3
                self.var.abstraction_SwGw_actual_irrigation_M3Month += self.var.abstraction_SwGw_actual_irrigation_M3 +self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3
                
            # ************************************************************
            # 18. E-flow indicator 
            # ************************************************************
            self.var.EFlowIndicator = np.where(self.var.ChanQ < self.var.EFlowThreshold, maskinfo.in_zero() + 1.0, maskinfo.in_zero()) ## QUESTION! EPIC def: self.var.EFlowIndicator = (self.var.ChanQ < self.var.EFlowThreshold).astype(np.uint8) --> same?
            # if ChanQ is less than EflowThreshold, EFlowIndicator becomes 1


            # ************************************************************
            # 19. update state variables                             *** 
            # ************************************************************
            # CM Update state variables for changes to W1a[2] and W1b[2]
            
            veg = "Irrigated_prescribed"
            iveg,ilanduse,_ = self.var.get_landuse_and_indexes_from_vegetation_GLOBAL(veg)

            self.var.Theta1a.values[iveg] = self.var.W1a.values[iveg] / self.var.SoilDepth1a.values[ilanduse] 
            self.var.Theta1b.values[iveg] = self.var.W1b.values[iveg] / self.var.SoilDepth1b.values[ilanduse]

            if option.get('repPaddyRiceDebug') is True:
                # ************************************************************
                # 20. Check if we abstracted more water for PaddyRice then available water, and write a txt file (known issue, to be fixed)
                # (issue for Paddy Rice Water Abstraction)
                # ************************************************************
                unique_regions, index = np.unique(self.var.WUseRegionC, return_index=True)
                areatotal_PaddyRiceWaterAbstractionFromSurfaceWaterM3 = np.take(np.bincount(self.var.WUseRegionC, weights=self.var.PaddyRiceWaterAbstractionFromSurfaceWaterM3), self.var.WUseRegionC)
                for region, idx in zip(unique_regions, index):
                    if (areatotal_PaddyRiceWaterAbstractionFromSurfaceWaterM3[idx]>0.0) and (self.var.areatotal_withdrawal_LakRes_actual_M3[idx] + \
                                                                                             self.var.AreaTotalAvailableWaterFromChannelsM3[idx] - \
                                                                                             areatotal_withdrawal_SW_required[idx] < 0.0):
                        header = None
                        if not os.path.exists(self.debug_paddyrice_filename):
                            header = "Step, Region, areatotal_PaddyRiceWaterAbstractionFromSurfaceWaterM3, " \
                                     "areatotal_withdrawal_LakRes_actual_M3, AreaTotalAvailableWaterFromChannelsM3, " \
                                     "areatotal_withdrawal_SW_required, areatotal_withdrawal_SW_except_PaddyRice_required\n"
                        message = f"{self.var.currentStep}, {region}, {areatotal_PaddyRiceWaterAbstractionFromSurfaceWaterM3[idx]}, " \
                                  f"{self.var.areatotal_withdrawal_LakRes_actual_M3[idx]}, {self.var.AreaTotalAvailableWaterFromChannelsM3[idx]}, " \
                                  f"{areatotal_withdrawal_SW_required[idx]}, {areatotal_withdrawal_SW_required[idx]-areatotal_PaddyRiceWaterAbstractionFromSurfaceWaterM3[idx]}\n"
                        #print(message)
                        try:
                            # Open the file in write mode
                            with open(self.debug_paddyrice_filename, 'a') as file:
                                if header is not None:
                                    file.write(header)
                                # Write the message to the file
                                file.write(message)
                        except IOError:
                            print("Error accessing file {0} (2)".format(self.debug_paddyrice_filename))

#from numba import njit
#from builtins import max, min
#
#@njit
#def smoothLZ(in_LZ, neighbours_aquifer, counts, weight):
#    smoothed_LZ = in_LZ.copy()
#    for p in np.arange(in_LZ.size):
#        smoothed_LZ[p] = in_LZ[neighbours_aquifer[p,:counts[p]]].mean()
#    out_LZ = (1. - weight) * in_LZ + weight * smoothed_LZ
#    out_LZ -= weight * (smoothed_LZ.mean() - in_LZ.mean()) # correct total water balance
#    return out_LZ
#
#@njit
#def neighbours4GWsmooth(aquifer_mask, halfwidth):
#    rows, cols = np.where(aquifer_mask)
#    pixels = np.full(aquifer_mask.shape, -1)
#    for p in range(rows.size):
#        pixels[rows[p],cols[p]] = p
#    neighbours = np.full((rows.size, (1 + 2*halfwidth)**2), -1)
#    counts = np.zeros(rows.size, np.int64)
#    for p in range(rows.size):
#        win_rows = windowRange(rows[p], aquifer_mask.shape[0], halfwidth)
#        win_cols = windowRange(cols[p], aquifer_mask.shape[1], halfwidth)
#        for v in win_rows:
#            for h in win_cols:
#                if pixels[v,h] != -1:
#                    neighbours[p,counts[p]] = pixels[v,h]
#                    counts[p] += 1
#    return neighbours[:,:counts.max()], counts
#    
#@njit
#def windowRange(pix, dim_size, halfwidth):
#    return range(max(0, pix - halfwidth), min(dim_size, pix + halfwidth + 1))

          
                
           
