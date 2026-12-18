"""
Copyright 2019 European Union
Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission  subsequent versions of the EUPL (the "Licence");
You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:
https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt
Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed on an "AS IS" basis,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

Compiled element-wise steps of the water abstraction module (demand of the sectors, regional allocation,
actual abstraction and irrigation). The sums over the water use regions (np.bincount) stay in the module, so that
every regional summation keeps its order.
The kernels of the first section are called directly. In the second section each expression is written once as a
plain function; it is compiled as a kernel, and the public function uses the kernel when all array operands are
float64 (scalar operands float64 numbers) and evaluates the plain function with numpy otherwise, so that numpy's
type promotion of mixed float32/float64 operands is kept.
"""
from __future__ import absolute_import, print_function
import numpy as np
from numba import njit, prange
from ..global_modules.settings import MaskInfo
from .numba_helpers import select_float, with_numpy_where, are_float64, are_float64_arrays


# ---------------------------------------------------------------------------
# Demand of the sectors, irrigation demand, regional abstraction and return flow (compiled kernels)
# ---------------------------------------------------------------------------

@njit(parallel=True, fastmath=False, cache=True)
def computeLivestockDemand(LivestockDemandMM, LivestockConsumptiveUseFraction,
                           FractionGroundwaterUsed, FractionSurfaceWaterUseDomLivInd,
                           FractionNonConventionalWaterUsed, MMtoM3):
    """Per-pixel livestock water demand: consumption and abstraction from groundwater and surface water."""
    consumption_required_livestock_MM = LivestockDemandMM * LivestockConsumptiveUseFraction
    consumption_GW_livestock_MM = consumption_required_livestock_MM * FractionGroundwaterUsed
    consumption_SW_required_livestock_MM = consumption_required_livestock_MM * FractionSurfaceWaterUseDomLivInd
    # consumption_NC_required_livestock_MM = consumption_required_livestock_MM * FractionNonConventionalWaterUsed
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
    """Per-pixel domestic water demand (including leakage): consumption and abstraction from groundwater and
    surface water."""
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
    """Per-pixel industrial water demand: consumption and abstraction from groundwater and surface water."""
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
    """Per-pixel energy water demand. All energy abstraction is taken from surface water."""
    consumption_required_energy_MM = EnergyDemandMM * EnergyConsumptiveUseFraction
    abstraction_SW_required_energy_M3 = EnergyDemandMM * MMtoM3
    return consumption_required_energy_MM, abstraction_SW_required_energy_M3

def as_pixel_array(x, template):
    """Return ``x`` as a float64 array matching ``template``'s shape.

    Some bindings (e.g. IrrigationMult or the efficiency maps) can be scalar
    values instead of per-pixel maps. Scalars are broadcast to a uniform array
    so that the kernels take arrays only. Arrays are passed through unmodified.
    """
    a = np.asarray(x, dtype=np.float64)
    if a.ndim == 0:
        return np.full(template.shape, float(a), np.float64)
    return a


@njit(parallel=True, fastmath=False, cache=True)
def computeIrrigationDemand(RWS_iveg, potential_transpiration_iveg, W1_iveg, WWP1_iluse,
                            SoilFraction_iveg, isFrozenSoil, IrrigationMult,
                            IrrigationEfficiency, ConveyanceEfficiency, MMtoM3):
    """Per-pixel irrigation water demand of the Irrigated_prescribed vegetation index (the caller passes the
    already gathered sub-arrays). Returns the transpiration Ta (not below 0), the consumption and abstraction
    required for irrigation [mm] and the abstraction required [m3]."""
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
    """Re-used water partition and surface water / groundwater split of the irrigation demand. The caller
    updates the running ActualAccumulatedReUsedWaterM3 (accumulator reset on the first calendar day) from the
    re-use output."""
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
    """Channel withdrawal against the available water of the water use region. The caller passes
    AreaTotalAvailableWaterFromChannelsM3 already gathered with np.take(np.bincount(...), ...) (the regional
    sum stays in the module) and the available water of each pixel after the e-flow clamp,
    PixelAvailableWaterFromChannelsM3."""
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
def replaceNaNWithZero(a):
    """Copy of a with NaN replaced by 0 (np.where(np.isnan(a), 0, a))."""
    out = a.copy()
    for p in prange(out.size):
        if np.isnan(out[p]):
            out[p] = 0.0
    return out


@njit(parallel=True, fastmath=False, cache=True)
def computeGroundwaterAbstractionUpdate(LZ, abstraction_GW_actual_M3, M3toMM,
                                        IrriLossCUM, abstraction_GW_noReturn_M3,
                                        consumption_GW_noReturn_M3, InvNoRoutSteps):
    """Groundwater mass balance of the abstraction and return flow. Updates LZ (lower zone storage, mm) and
    IrriLossCUM (irrigation loss, m3) in place and returns the return flow to the channel per routing step,
    set to 0 where it is below 1e-18 (NaN is kept)."""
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
    """Actual abstraction and consumption of the sectors without return flow: the required surface water
    abstraction and consumption are multiplied by the fraction met in the water use region. Inputs are the
    outputs of the demand kernels above."""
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


# ---------------------------------------------------------------------------
# Expressions written once as plain functions: kernel for float64 operands, numpy otherwise
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Aggregated required abstraction, consumption and withdrawal
# ---------------------------------------------------------------------------

def _required_water_use_totals_expr(abstraction_required_domestic_M3, abstraction_required_livestock_M3,
                               abstraction_required_industry_M3, abstraction_SW_required_energy_M3, Paddy,
                               abstraction_required_irrigation_M3,
                               abstraction_GW_domestic_M3, abstraction_GW_livestock_M3, abstraction_GW_industry_M3,
                               abstraction_SW_required_domestic_M3, abstraction_SW_required_livestock_M3,
                               abstraction_SW_required_industry_M3, abstraction_SW_required_irrigation_M3,
                               abstraction_GW_required_irrigation_M3,
                               consumption_GW_domestic_MM, consumption_GW_livestock_MM, consumption_GW_industry_MM,
                               consumption_SW_required_domestic_MM, consumption_SW_required_livestock_MM,
                               consumption_SW_required_industry_MM, consumption_required_energy_MM,
                               consumption_GW_required_irrigation_MM, consumption_SW_required_irrigation_MM, MMtoM3):
    abstraction_allSources_required_M3 = abstraction_required_domestic_M3 + abstraction_required_livestock_M3 + abstraction_required_industry_M3 + abstraction_SW_required_energy_M3 + Paddy + abstraction_required_irrigation_M3
    abstraction_GW_noReturn_M3 = abstraction_GW_domestic_M3 + abstraction_GW_livestock_M3 + abstraction_GW_industry_M3
    abstraction_SW_required_M3 = abstraction_SW_required_domestic_M3 + abstraction_SW_required_livestock_M3 + abstraction_SW_required_industry_M3 + abstraction_SW_required_energy_M3 + abstraction_SW_required_irrigation_M3 + Paddy
    abstraction_SwGw_required_M3 = abstraction_SW_required_M3 + abstraction_GW_required_irrigation_M3 + abstraction_GW_noReturn_M3
    consumption_GW_noReturn_M3 = (consumption_GW_domestic_MM + consumption_GW_livestock_MM + consumption_GW_industry_MM) * MMtoM3
    consumption_SW_required_noReturn_M3 = (consumption_SW_required_domestic_MM + consumption_SW_required_livestock_MM + consumption_SW_required_industry_MM + consumption_required_energy_MM) * MMtoM3
    consumption_SwGw_required_M3 = (consumption_GW_required_irrigation_MM + consumption_SW_required_irrigation_MM) * MMtoM3 + Paddy + consumption_GW_noReturn_M3 + consumption_SW_required_noReturn_M3
    withdrawal_SW_required = consumption_SW_required_noReturn_M3 + abstraction_SW_required_irrigation_M3 + Paddy
    return (abstraction_allSources_required_M3, abstraction_SW_required_M3, abstraction_SwGw_required_M3,
            consumption_GW_noReturn_M3, consumption_SW_required_noReturn_M3, consumption_SwGw_required_M3,
            withdrawal_SW_required)


_required_water_use_totals_kernel = njit(parallel=True, fastmath=False, cache=True)(_required_water_use_totals_expr)


def required_water_use_totals(abstraction_required_domestic_M3, abstraction_required_livestock_M3,
                              abstraction_required_industry_M3, abstraction_SW_required_energy_M3, Paddy,
                              abstraction_required_irrigation_M3,
                              abstraction_GW_domestic_M3, abstraction_GW_livestock_M3, abstraction_GW_industry_M3,
                              abstraction_SW_required_domestic_M3, abstraction_SW_required_livestock_M3,
                              abstraction_SW_required_industry_M3, abstraction_SW_required_irrigation_M3,
                              abstraction_GW_required_irrigation_M3,
                              consumption_GW_domestic_MM, consumption_GW_livestock_MM, consumption_GW_industry_MM,
                              consumption_SW_required_domestic_MM, consumption_SW_required_livestock_MM,
                              consumption_SW_required_industry_MM, consumption_required_energy_MM,
                              consumption_GW_required_irrigation_MM, consumption_SW_required_irrigation_MM, MMtoM3):
    """ Required abstraction and consumption of all sectors [m3 per time interval] (Paddy is the water needed for
    paddy rice): sum of the required abstractions of all sources (domestic, livestock, industry, energy, paddy rice,
    irrigation); required abstraction from surface water; required abstraction from surface water and groundwater
    (adding the groundwater abstraction of irrigation and of the sectors without return flow); consumption from
    groundwater and surface water of the sectors without return flow (mm -> m3); total required consumption;
    and the withdrawal required from surface water bodies (abstraction minus instantaneous return flow).
    Returns abstraction_allSources_required_M3, abstraction_SW_required_M3, abstraction_SwGw_required_M3,
    consumption_GW_noReturn_M3, consumption_SW_required_noReturn_M3, consumption_SwGw_required_M3,
    withdrawal_SW_required. """
    args = (abstraction_required_domestic_M3, abstraction_required_livestock_M3,
            abstraction_required_industry_M3, abstraction_SW_required_energy_M3, Paddy,
            abstraction_required_irrigation_M3,
            abstraction_GW_domestic_M3, abstraction_GW_livestock_M3, abstraction_GW_industry_M3,
            abstraction_SW_required_domestic_M3, abstraction_SW_required_livestock_M3,
            abstraction_SW_required_industry_M3, abstraction_SW_required_irrigation_M3,
            abstraction_GW_required_irrigation_M3,
            consumption_GW_domestic_MM, consumption_GW_livestock_MM, consumption_GW_industry_MM,
            consumption_SW_required_domestic_MM, consumption_SW_required_livestock_MM,
            consumption_SW_required_industry_MM, consumption_required_energy_MM,
            consumption_GW_required_irrigation_MM, consumption_SW_required_irrigation_MM, MMtoM3)
    if are_float64(*args) and are_float64_arrays(MMtoM3, Paddy, abstraction_SW_required_irrigation_M3):
        return _required_water_use_totals_kernel(*args)
    return _required_water_use_totals_expr(*args)


# ---------------------------------------------------------------------------
# 9. Lakes and reservoirs abstraction, 10.1 withdrawal required from channels
# ---------------------------------------------------------------------------

def _lakes_reservoirs_abstraction_expr(FractionLakeReservoirWaterUsed, areatotal_withdrawal_SW_required,
                                  AreatotalPotentialAbstractionFromLakesAndReservoirsM3,
                                  PotentialAbstractionFromLakesM3, PotentialAbstractionFromReservoirsM3, zero):
    # zero: fraction where nothing is required or available, a number or a map of zeros of the model data type
    areatotal_withdrawal_LakRes_required_M3 = FractionLakeReservoirWaterUsed * areatotal_withdrawal_SW_required
    areatotal_withdrawal_LakRes_actual_M3 = np.minimum(areatotal_withdrawal_LakRes_required_M3,
                                                       AreatotalPotentialAbstractionFromLakesAndReservoirsM3)
    FractionAbstractedByLakesReservoirs = select_float(areatotal_withdrawal_SW_required > 0,
                                                       areatotal_withdrawal_LakRes_actual_M3 / areatotal_withdrawal_SW_required, zero)
    FractionLakesReservoirsEmptying = select_float(AreatotalPotentialAbstractionFromLakesAndReservoirsM3 > 0,
                                                   areatotal_withdrawal_LakRes_actual_M3 / AreatotalPotentialAbstractionFromLakesAndReservoirsM3, zero)
    LakeAbstractionM3 = PotentialAbstractionFromLakesM3 * FractionLakesReservoirsEmptying
    ReservoirAbstractionM3 = PotentialAbstractionFromReservoirsM3 * FractionLakesReservoirsEmptying
    areatotal_withdrawal_CH_required_M3 = np.maximum(areatotal_withdrawal_SW_required - areatotal_withdrawal_LakRes_actual_M3, 0.0)
    return (areatotal_withdrawal_LakRes_actual_M3, FractionAbstractedByLakesReservoirs, LakeAbstractionM3,
            ReservoirAbstractionM3, areatotal_withdrawal_CH_required_M3)


_lakes_reservoirs_abstraction_kernel = njit(parallel=True, fastmath=False, cache=True)(_lakes_reservoirs_abstraction_expr)
_lakes_reservoirs_abstraction_numpy = with_numpy_where(_lakes_reservoirs_abstraction_expr)


def lakes_reservoirs_abstraction(FractionLakeReservoirWaterUsed, areatotal_withdrawal_SW_required,
                                 AreatotalPotentialAbstractionFromLakesAndReservoirsM3,
                                 PotentialAbstractionFromLakesM3, PotentialAbstractionFromReservoirsM3):
    """ Abstraction from lakes and reservoirs [m3] of the water use regions (arrays hold the regional totals in
    each pixel of the region): the required abstraction from lakes and reservoirs is the fraction
    FractionLakeReservoirWaterUsed of the required surface water withdrawal; the actual one is limited by the
    potential abstraction. Returns the actual regional abstraction, the fraction of the required surface water
    withdrawal abstracted by lakes and reservoirs (0 where nothing is required), the abstraction of the lakes
    and of the reservoirs of each pixel (the potential abstraction times the fraction of the potential
    abstraction used) and the withdrawal required from channels (the rest, not below 0). """
    args = (FractionLakeReservoirWaterUsed, areatotal_withdrawal_SW_required,
            AreatotalPotentialAbstractionFromLakesAndReservoirsM3, PotentialAbstractionFromLakesM3,
            PotentialAbstractionFromReservoirsM3)
    if are_float64(*args) and are_float64_arrays(areatotal_withdrawal_SW_required):
        return _lakes_reservoirs_abstraction_kernel(*args, 0.0)
    return _lakes_reservoirs_abstraction_numpy(*args, MaskInfo.instance().in_zero())


# ---------------------------------------------------------------------------
# 10. Channel withdrawal
# ---------------------------------------------------------------------------

def _pixel_available_water_from_channels_expr(ChanM3, EFlowThreshold, DtSec, zero):
    # zero: lower bound 0, a number or a map of zeros of the model data type
    return np.maximum(ChanM3 - EFlowThreshold * DtSec, zero)


_pixel_available_water_from_channels_kernel = njit(parallel=True, fastmath=False, cache=True)(_pixel_available_water_from_channels_expr)


def pixel_available_water_from_channels(ChanM3, EFlowThreshold, DtSec):
    """ Water that can be abstracted from the channel of each pixel [m3]: the channel storage minus the storage
    that keeps the e-flow minimum EFlowThreshold [m3/s] for a time step, not below 0. """
    if are_float64(ChanM3, EFlowThreshold, DtSec) and are_float64_arrays(ChanM3):
        return _pixel_available_water_from_channels_kernel(ChanM3, EFlowThreshold, DtSec, 0.0)
    return _pixel_available_water_from_channels_expr(ChanM3, EFlowThreshold, DtSec, MaskInfo.instance().in_zero())


def _surface_water_shortage_and_withdrawal_expr(areatotal_withdrawal_CH_required_M3, areatotal_withdrawal_CH_actual_M3,
                                           withdrawal_CH_actual_M3, LakeAbstractionM3, ReservoirAbstractionM3):
    areatotal_shortage_SW_M3 = np.maximum(areatotal_withdrawal_CH_required_M3 - areatotal_withdrawal_CH_actual_M3, 0.)
    withdrawal_SW_actual_M3 = withdrawal_CH_actual_M3 + LakeAbstractionM3 + ReservoirAbstractionM3
    return areatotal_shortage_SW_M3, withdrawal_SW_actual_M3


_surface_water_shortage_and_withdrawal_kernel = njit(parallel=True, fastmath=False, cache=True)(_surface_water_shortage_and_withdrawal_expr)


def surface_water_shortage_and_withdrawal(areatotal_withdrawal_CH_required_M3, areatotal_withdrawal_CH_actual_M3,
                                          withdrawal_CH_actual_M3, LakeAbstractionM3, ReservoirAbstractionM3):
    """ Surface water shortage of the water use regions [m3] (channel withdrawal required minus actual, not below 0)
    and the actual withdrawal from all surface water bodies of each pixel [m3] (channels, lakes, reservoirs).
    Returns areatotal_shortage_SW_M3, withdrawal_SW_actual_M3. """
    args = (areatotal_withdrawal_CH_required_M3, areatotal_withdrawal_CH_actual_M3, withdrawal_CH_actual_M3,
            LakeAbstractionM3, ReservoirAbstractionM3)
    if are_float64_arrays(*args):
        return _surface_water_shortage_and_withdrawal_kernel(*args)
    return _surface_water_shortage_and_withdrawal_expr(*args)


# ---------------------------------------------------------------------------
# 12. Channel water allocation handling scarcity, 13. actual surface water abstractions
# ---------------------------------------------------------------------------

def _channel_allocation_actual_expr(areatotal_abstraction_CH_required_irrigation_M3, areatotal_shortage_SW_M3,
                               abstraction_CH_required_irrigation_M3, areatotal_withdrawal_CH_required_noReturn_M3):
    irrabs_minus_shortage_ATCHM3 = areatotal_abstraction_CH_required_irrigation_M3 - areatotal_shortage_SW_M3
    areatotal_abstraction_CH_actual_irrigation_M3 = np.maximum(irrabs_minus_shortage_ATCHM3, 0.)
    fraction_met_CH_irrigation = np.minimum(select_float(areatotal_abstraction_CH_required_irrigation_M3 > 0,
                                                         areatotal_abstraction_CH_actual_irrigation_M3 / areatotal_abstraction_CH_required_irrigation_M3, 0.0), 1.0)
    abstraction_CH_actual_irrigation_M3 = abstraction_CH_required_irrigation_M3 * fraction_met_CH_irrigation
    areatotal_shortage_CH_beyondIrrigation_M3 = np.maximum(-irrabs_minus_shortage_ATCHM3, 0.)
    areatotal_withdrawal_CH_actual_noReturn_M3 = np.maximum(areatotal_withdrawal_CH_required_noReturn_M3 - areatotal_shortage_CH_beyondIrrigation_M3, 0.)
    fraction_met_CH_noReturn = np.minimum(select_float(areatotal_withdrawal_CH_required_noReturn_M3 > 0,
                                                       areatotal_withdrawal_CH_actual_noReturn_M3 / areatotal_withdrawal_CH_required_noReturn_M3, 0.0), 1.0)
    return fraction_met_CH_irrigation, abstraction_CH_actual_irrigation_M3, fraction_met_CH_noReturn


_channel_allocation_actual_kernel = njit(parallel=True, fastmath=False, cache=True)(_channel_allocation_actual_expr)
_channel_allocation_actual_numpy = with_numpy_where(_channel_allocation_actual_expr)


def channel_allocation_actual(areatotal_abstraction_CH_required_irrigation_M3, areatotal_shortage_SW_M3,
                              abstraction_CH_required_irrigation_M3, areatotal_withdrawal_CH_required_noReturn_M3):
    """ Allocation of the channel water in regions with water shortage: irrigation is reduced first (the fraction
    of the required channel abstraction that is met, not above 1, and the actual abstraction of each pixel),
    the sectors without return flow (energy, domestic, livestock, industry) are reduced by the shortage that remains.
    Arguments are the regional totals (in each pixel of the region) of the required irrigation abstraction, of the
    surface water shortage and of the withdrawal required by the sectors without return flow, and the required
    irrigation abstraction of each pixel [m3]. Returns fraction_met_CH_irrigation,
    abstraction_CH_actual_irrigation_M3, fraction_met_CH_noReturn. """
    args = (areatotal_abstraction_CH_required_irrigation_M3, areatotal_shortage_SW_M3,
            abstraction_CH_required_irrigation_M3, areatotal_withdrawal_CH_required_noReturn_M3)
    if are_float64_arrays(*args):
        return _channel_allocation_actual_kernel(*args)
    return _channel_allocation_actual_numpy(*args)


def _surface_water_actual_irrigation_and_fractions_expr(abstraction_SW_required_irrigation_M3,
                                                   FractionAbstractedByLakesReservoirs,
                                                   abstraction_CH_actual_irrigation_M3, fraction_met_CH_irrigation,
                                                   fraction_met_CH_noReturn):
    abstraction_SW_actual_irrigation_M3 = abstraction_SW_required_irrigation_M3 * FractionAbstractedByLakesReservoirs + abstraction_CH_actual_irrigation_M3
    fraction_met_SW_irrigation = np.minimum(FractionAbstractedByLakesReservoirs + fraction_met_CH_irrigation * (1.0 - FractionAbstractedByLakesReservoirs), 1.0)
    fraction_met_SW_noReturn = np.minimum(FractionAbstractedByLakesReservoirs + fraction_met_CH_noReturn * (1.0 - FractionAbstractedByLakesReservoirs), 1.0)
    return abstraction_SW_actual_irrigation_M3, fraction_met_SW_irrigation, fraction_met_SW_noReturn


_surface_water_actual_irrigation_and_fractions_kernel = njit(parallel=True, fastmath=False, cache=True)(_surface_water_actual_irrigation_and_fractions_expr)


def surface_water_actual_irrigation_and_fractions(abstraction_SW_required_irrigation_M3,
                                                  FractionAbstractedByLakesReservoirs,
                                                  abstraction_CH_actual_irrigation_M3, fraction_met_CH_irrigation,
                                                  fraction_met_CH_noReturn):
    """ Actual surface water abstraction of irrigation [m3] (lakes and reservoirs plus channels) and the fraction
    of the required surface water abstraction that is met (lakes and reservoirs, then the channel fraction on the
    rest; not above 1) for irrigation and for the sectors without return flow.
    Returns abstraction_SW_actual_irrigation_M3, fraction_met_SW_irrigation, fraction_met_SW_noReturn. """
    args = (abstraction_SW_required_irrigation_M3, FractionAbstractedByLakesReservoirs,
            abstraction_CH_actual_irrigation_M3, fraction_met_CH_irrigation, fraction_met_CH_noReturn)
    if are_float64_arrays(*args):
        return _surface_water_actual_irrigation_and_fractions_kernel(*args)
    return _surface_water_actual_irrigation_and_fractions_expr(*args)


# ---------------------------------------------------------------------------
# 14. Actual consumption and 15.1 actual abstraction of irrigation
# ---------------------------------------------------------------------------

def _actual_consumption_and_irrigation_abstraction_expr(consumption_GW_actual_irrigation_MM,
                                                   consumption_SW_required_irrigation_MM, fraction_met_SW_irrigation,
                                                   consumption_actual_energy_MM, consumption_actual_domestic_MM,
                                                   consumption_actual_livestock_MM, consumption_actual_industry_MM,
                                                   MMtoM3, Paddy, abstraction_SW_actual_irrigation_M3,
                                                   abstraction_GW_actual_irrigation_M3):
    consumption_actual_irrigation_MM = consumption_GW_actual_irrigation_MM + consumption_SW_required_irrigation_MM * fraction_met_SW_irrigation
    consumption_SwGw_actual_M3 = (consumption_actual_irrigation_MM + consumption_actual_energy_MM + consumption_actual_domestic_MM + consumption_actual_livestock_MM + consumption_actual_industry_MM) * MMtoM3 + Paddy
    abstraction_SwGw_actual_irrigation_M3 = abstraction_SW_actual_irrigation_M3 + abstraction_GW_actual_irrigation_M3
    return consumption_actual_irrigation_MM, consumption_SwGw_actual_M3, abstraction_SwGw_actual_irrigation_M3


_actual_consumption_and_irrigation_abstraction_kernel = njit(parallel=True, fastmath=False, cache=True)(_actual_consumption_and_irrigation_abstraction_expr)


def actual_consumption_and_irrigation_abstraction(consumption_GW_actual_irrigation_MM,
                                                  consumption_SW_required_irrigation_MM, fraction_met_SW_irrigation,
                                                  consumption_actual_energy_MM, consumption_actual_domestic_MM,
                                                  consumption_actual_livestock_MM, consumption_actual_industry_MM,
                                                  MMtoM3, Paddy, abstraction_SW_actual_irrigation_M3,
                                                  abstraction_GW_actual_irrigation_M3):
    """ Actual consumption of irrigation [mm] (groundwater plus the met part of the required surface water
    consumption), actual consumption of all sectors from surface water and groundwater [m3] (Paddy is the water
    needed for paddy rice) and the actual abstraction of irrigation from surface water and groundwater [m3].
    Returns consumption_actual_irrigation_MM, consumption_SwGw_actual_M3, abstraction_SwGw_actual_irrigation_M3. """
    args = (consumption_GW_actual_irrigation_MM, consumption_SW_required_irrigation_MM, fraction_met_SW_irrigation,
            consumption_actual_energy_MM, consumption_actual_domestic_MM, consumption_actual_livestock_MM,
            consumption_actual_industry_MM, MMtoM3, Paddy, abstraction_SW_actual_irrigation_M3,
            abstraction_GW_actual_irrigation_M3)
    if are_float64(*args) and are_float64_arrays(MMtoM3, Paddy, consumption_actual_energy_MM):
        return _actual_consumption_and_irrigation_abstraction_kernel(*args)
    return _actual_consumption_and_irrigation_abstraction_expr(*args)


# ---------------------------------------------------------------------------
# 15.2 Irrigation applied on the Irrigated_prescribed fraction
# ---------------------------------------------------------------------------

def _irrigation_application_expr(abstraction_SwGw_actual_irrigation_M3, irrigation_withdrawal_EPIC, M3toMM, SoilFraction,
                            WFilla, WFillb, MMtoM3, efficiency_irrigation, W1a, W1b, W1, Ta, IrriLossCUM):
    irrigation_for_prescribed = np.maximum(abstraction_SwGw_actual_irrigation_M3 - irrigation_withdrawal_EPIC, 0.0)
    IrrigationWaterDemand = irrigation_for_prescribed * M3toMM
    IrrigationWaterDemand = select_float(SoilFraction > 0, IrrigationWaterDemand / SoilFraction, 0.0)
    Wold = W1.copy()
    IrrigationDemandW1b = np.maximum(IrrigationWaterDemand - np.maximum(WFilla - W1a, 0.0), 0.0)
    # the soil moisture is stored in the arrays (of the model data type) before the change of storage is computed
    W1a[:] = select_float(W1a >= WFilla, W1a, np.minimum(WFilla, W1a + IrrigationWaterDemand))
    W1b[:] = select_float(W1b >= WFillb, W1b, np.minimum(WFillb, W1b + IrrigationDemandW1b))
    W1[:] = W1a + W1b
    Wdiff = W1 - Wold
    Ta[:] = Ta + IrrigationWaterDemand - Wdiff
    IrriLossCUM += irrigation_for_prescribed * efficiency_irrigation - Wdiff * MMtoM3 * SoilFraction


_irrigation_application_kernel = njit(parallel=True, fastmath=False, cache=True)(_irrigation_application_expr)
_irrigation_application_numpy = with_numpy_where(_irrigation_application_expr)


def irrigation_application(abstraction_SwGw_actual_irrigation_M3, irrigation_withdrawal_EPIC, M3toMM, SoilFraction,
                           WFilla, WFillb, MMtoM3, efficiency_irrigation, W1a, W1b, W1, Ta, IrriLossCUM):
    """ Irrigation of the Irrigated_prescribed fraction: the actual abstraction (not the part applied to the
    interactive crops, irrigation_withdrawal_EPIC) is applied as a water depth [mm] over the soil fraction. If the
    soil moisture of layer 1a (1b) is below the filling target WFilla (WFillb), it is filled up to the target (the
    demand not taken by layer 1a goes to layer 1b); there is no water demand if the soil is frozen. Soil moisture
    W1a, W1b, W1 and transpiration Ta [mm] of the fraction (rows) and the irrigation loss IrriLossCUM [m3] are
    updated in place (the irrigation water is added to Ta; the irrigation loss is the water not stored in the soil). """
    if isinstance(irrigation_withdrawal_EPIC, (int, np.integer)):
        irrigation_withdrawal_EPIC = float(irrigation_withdrawal_EPIC)
    args = (abstraction_SwGw_actual_irrigation_M3, irrigation_withdrawal_EPIC, M3toMM, SoilFraction, WFilla, WFillb,
            MMtoM3, efficiency_irrigation, W1a, W1b, W1, Ta, IrriLossCUM)
    if (are_float64(*args) and are_float64_arrays(abstraction_SwGw_actual_irrigation_M3, M3toMM, SoilFraction, WFilla,
                                                  WFillb, MMtoM3, W1a, W1b, W1, Ta, IrriLossCUM)):
        _irrigation_application_kernel(*args)
        return
    _irrigation_application_numpy(*args)


# ---------------------------------------------------------------------------
# 18. E-flow indicator
# ---------------------------------------------------------------------------

def _eflow_indicator_expr(ChanQ, EFlowThreshold, zero, one):
    # zero, one: numbers or maps of the model data type
    return select_float(ChanQ < EFlowThreshold, one, zero)


_eflow_indicator_kernel = njit(parallel=True, fastmath=False, cache=True)(_eflow_indicator_expr)
_eflow_indicator_numpy = with_numpy_where(_eflow_indicator_expr)


def eflow_indicator(ChanQ, EFlowThreshold):
    """ E-flow indicator: 1 where the discharge ChanQ is less than the e-flow threshold EFlowThreshold, else 0. """
    if are_float64_arrays(ChanQ) and are_float64(EFlowThreshold):
        return _eflow_indicator_kernel(ChanQ, EFlowThreshold, 0.0, 1.0)
    zero = MaskInfo.instance().in_zero()
    return _eflow_indicator_numpy(ChanQ, EFlowThreshold, zero, zero + 1.0)
