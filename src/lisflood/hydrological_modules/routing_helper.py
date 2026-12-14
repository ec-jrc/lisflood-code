"""
Copyright 2019 European Union
Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission  subsequent versions of the EUPL (the "Licence");
You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:
https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt
Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed on an "AS IS" basis,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

Element-wise helper steps of the channel routing (sideflow assembly, MCT discharge clamping, split-routing
selections, transmission loss accumulation) compiled as whole-array expressions.

Each public function evaluates the compiled kernel when all array operands are float64 (and masks are bool).
With any other operand dtype (e.g. float32 arrays of modelPrecision=float32) the same expression is evaluated
by numpy, so that numpy's type promotion of mixed float32/float64 operands is kept.
Discharge exponent (power) expressions are not part of this module.
"""
from __future__ import absolute_import, print_function
import numpy as np
from numba import njit
from .snow import select_float


def _are_float64(*arrays):
    return all(isinstance(a, np.ndarray) and a.dtype == np.float64 for a in arrays)


def _are_bool(*arrays):
    return all(isinstance(a, np.ndarray) and a.dtype == np.bool_ for a in arrays)


# ---------------------------------------------------------------------------
# Sideflow assembly
# ---------------------------------------------------------------------------

@njit(parallel=True, fastmath=False, cache=True)
def _sideflow_kinematic(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting):
    return select_float(IsChannelKinematic, SideflowChanM3 * InvChanLength * InvDtRouting, 0.0)


def sideflow_kinematic(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting):
    """ Sideflow [m3/s/m channel length] in kinematic and split routing cells from the sideflow volume [m3]
    per routing sub step; 0 in the other cells. """
    if _are_float64(SideflowChanM3, InvChanLength) and _are_bool(IsChannelKinematic):
        return _sideflow_kinematic(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting)
    return np.where(IsChannelKinematic, SideflowChanM3 * InvChanLength * InvDtRouting, 0)


@njit(parallel=True, fastmath=False, cache=True)
def _sideflow_mct(SideflowChanM3, IsChannelMCT, InvDtRouting):
    return select_float(IsChannelMCT, SideflowChanM3 * InvDtRouting, 0.0)


def sideflow_mct(SideflowChanM3, IsChannelMCT, InvDtRouting):
    """ Sideflow [m3/s] in MCT cells from the sideflow volume [m3] per routing sub step; 0 in the other cells. """
    if _are_float64(SideflowChanM3) and _are_bool(IsChannelMCT):
        return _sideflow_mct(SideflowChanM3, IsChannelMCT, InvDtRouting)
    return np.where(IsChannelMCT, SideflowChanM3 * InvDtRouting, 0)


# ---------------------------------------------------------------------------
# MCT: consistency of the average and the instantaneous outflow
# ---------------------------------------------------------------------------

@njit(parallel=True, fastmath=False, cache=True)
def _mct_clamp_avg(ChanQ, ChanQAvgDt, IsChannelMCT):
    # Case 1: average outflow too small relative to the instantaneous outflow (flood arrival)
    ChanQAvgDt1 = select_float(IsChannelMCT & (ChanQ > 0.1) & (ChanQAvgDt < 0.1 * ChanQ), ChanQ, ChanQAvgDt)
    # Case 2: average outflow too large relative to the instantaneous outflow (flood recession / cold start),
    # evaluated on the result of case 1
    return select_float(IsChannelMCT & (ChanQAvgDt1 > 0.1) & (ChanQ < 0.1 * ChanQAvgDt1), ChanQ, ChanQAvgDt1)


def mct_clamp_avg(ChanQ, ChanQAvgDt, IsChannelMCT):
    """ New average outflow in MCT cells where it differs by more than a factor 10 from the instantaneous
    outflow ChanQ: set to ChanQ (case 1: average too small, then case 2: average too large). """
    if _are_float64(ChanQ, ChanQAvgDt) and _are_bool(IsChannelMCT):
        return _mct_clamp_avg(ChanQ, ChanQAvgDt, IsChannelMCT)
    mct_avg_too_small = IsChannelMCT & (ChanQ > 0.1) & (ChanQAvgDt < 0.1 * ChanQ)
    ChanQAvgDt = np.where(mct_avg_too_small, ChanQ, ChanQAvgDt)
    mct_avg_too_large = IsChannelMCT & (ChanQAvgDt > 0.1) & (ChanQ < 0.1 * ChanQAvgDt)
    return np.where(mct_avg_too_large, ChanQ, ChanQAvgDt)


@njit(parallel=True, fastmath=False, cache=True)
def _dismask_warning_flag(ChanQ, ChanQAvgDt):
    return np.any(((ChanQ > 100.) | (ChanQAvgDt > 100.)) & ((ChanQ > 10 * ChanQAvgDt) | (ChanQ < 0.1 * ChanQAvgDt)))


def dismask_warning_flag(ChanQ, ChanQAvgDt):
    """ True if, in at least one cell where ChanQ or ChanQAvgDt exceeds 100 m3/s, ChanQ is more than 10 times
    larger or smaller than ChanQAvgDt. """
    if _are_float64(ChanQ, ChanQAvgDt):
        return bool(_dismask_warning_flag(ChanQ, ChanQAvgDt))
    dismask = (ChanQ > 100.) | (ChanQAvgDt > 100.)
    too_large = ChanQ[dismask] > 10 * ChanQAvgDt[dismask]
    too_small = ChanQ[dismask] < 0.1 * ChanQAvgDt[dismask]
    return bool(np.any(too_large | too_small))


# ---------------------------------------------------------------------------
# Split routing: main channel and second line of routing
# ---------------------------------------------------------------------------

@njit(parallel=True, fastmath=False, cache=True)
def _split_sideflow_main_channel(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
    SideflowRatio = select_float((ChanM3Kin + Chan2M3Kin) > 0, ChanM3Kin / (ChanM3Kin + Chan2M3Kin), 0.0)
    Sideflow1Chan = select_float((ChanM3Kin + Chan2M3Kin - Chan2M3Start) > M3Limit,
                                 SideflowRatio * SideflowChan, SideflowChan)
    return select_float(np.abs(SideflowChan) < 1e-7, SideflowChan, Sideflow1Chan)


def split_sideflow_main_channel(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
    """ Part of the sideflow [m3/s/m] given to the main channel: all of it when the total storage above
    bankfull is below M3Limit or when the sideflow is negligible, else the share of the main channel in the
    total storage. """
    if _are_float64(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
        return _split_sideflow_main_channel(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan)
    SideflowRatio = np.where((ChanM3Kin + Chan2M3Kin) > 0, ChanM3Kin / (ChanM3Kin + Chan2M3Kin), 0.0)
    Sideflow1Chan = np.where((ChanM3Kin + Chan2M3Kin - Chan2M3Start) > M3Limit,
                             SideflowRatio * SideflowChan, SideflowChan)
    return np.where(np.abs(SideflowChan) < 1e-7, SideflowChan, Sideflow1Chan)


@njit(parallel=True, fastmath=False, cache=True)
def _split_sideflow_second_line(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
    return (SideflowChan - Sideflow1Chan) + Chan2QStart * InvChanLength


def split_sideflow_second_line(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
    """ Sideflow [m3/s/m] of the second line of routing: the part not given to the main channel plus the
    constant discharge QLimit (Chan2QStart) per metre of channel length. """
    if _are_float64(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
        return _split_sideflow_second_line(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength)
    Sideflow2Chan = SideflowChan - Sideflow1Chan
    return Sideflow2Chan + Chan2QStart * InvChanLength


@njit(parallel=True, fastmath=False, cache=True)
def _split_total_outflow(ChanQKin, Chan2QKin, QLimit):
    return np.maximum(ChanQKin + Chan2QKin - QLimit, 0.0)


def split_total_outflow(ChanQKin, Chan2QKin, QLimit):
    """ Total outflow of the two lines of routing: main channel + second line - QLimit, not below 0. """
    if _are_float64(ChanQKin, Chan2QKin, QLimit):
        return _split_total_outflow(ChanQKin, Chan2QKin, QLimit)
    return np.maximum(ChanQKin + Chan2QKin - QLimit, 0)


@njit(parallel=True, fastmath=False, cache=True)
def _split_total_storage(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
    return ChanM3Kin + Chan2M3Kin - Chan2M3Start


def split_total_storage(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
    """ Total channel storage [m3]: main channel + second line - bankfull volume of the second line. """
    if _are_float64(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
        return _split_total_storage(ChanM3Kin, Chan2M3Kin, Chan2M3Start)
    return ChanM3Kin + Chan2M3Kin - Chan2M3Start


@njit(parallel=True, fastmath=False, cache=True)
def _split_second_line_storage(Chan2M3Kin, Chan2M3Start):
    return select_float((Chan2M3Kin - Chan2M3Start) < 0.0, Chan2M3Start, Chan2M3Kin)


def split_second_line_storage(Chan2M3Kin, Chan2M3Start):
    """ Storage [m3] of the second line of routing, not below its bankfull volume Chan2M3Start. """
    if _are_float64(Chan2M3Kin, Chan2M3Start):
        return _split_second_line_storage(Chan2M3Kin, Chan2M3Start)
    FldpM3 = Chan2M3Kin - Chan2M3Start
    return np.where(FldpM3 < 0.0, Chan2M3Start, Chan2M3Kin)


@njit(parallel=True, fastmath=False, cache=True)
def _split_cross_section_area_above_bankfull(Chan2M3Kin, Chan2M3Start, InvChanLength):
    return (Chan2M3Kin - Chan2M3Start) * InvChanLength


def split_cross_section_area_above_bankfull(Chan2M3Kin, Chan2M3Start, InvChanLength):
    """ Cross-section area [m2] above bankfull of the second line of routing. """
    if _are_float64(Chan2M3Kin, Chan2M3Start, InvChanLength):
        return _split_cross_section_area_above_bankfull(Chan2M3Kin, Chan2M3Start, InvChanLength)
    return (Chan2M3Kin - Chan2M3Start) * InvChanLength


# ---------------------------------------------------------------------------
# Transmission loss
# ---------------------------------------------------------------------------

@njit(parallel=True, fastmath=False, cache=True)
def _transmission_loss_volume(ChanQAvgDt, TransOut, TransSub, DtRouting):
    TransOut = select_float(TransSub > 1e-6, TransOut, ChanQAvgDt)
    return select_float((ChanQAvgDt - TransOut) > 0.0, (ChanQAvgDt - TransOut) * DtRouting, 0.0)


def transmission_loss_volume(ChanQAvgDt, TransOut, TransSub, DtRouting):
    """ Transmission loss volume [m3] of a routing sub step: (ChanQAvgDt - TransOut) * DtRouting where positive.
    TransOut is the outflow after transmission loss; it is replaced by ChanQAvgDt (no loss) where
    TransSub <= 1e-6. """
    if _are_float64(ChanQAvgDt, TransOut, TransSub):
        return _transmission_loss_volume(ChanQAvgDt, TransOut, TransSub, DtRouting)
    TransOut = np.where(TransSub > 1e-6, TransOut, ChanQAvgDt)
    return np.where((ChanQAvgDt - TransOut) > 0.0, (ChanQAvgDt - TransOut) * DtRouting, 0.0)


@njit(parallel=True, fastmath=False, cache=True)
def _transmission_loss_accumulate(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ):
    TransLossWBM3 += TransLossM3Dt
    TransCum += TransLossM3Dt
    TransLossQ += TransLossM3Dt / DtRouting


def transmission_loss_accumulate(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ):
    """ Adds the transmission loss volume of the sub step [m3] to the water balance and cumulated sums (in
    place) and its discharge equivalent [m3/s] to the reported loss discharge (in place). """
    if _are_float64(TransLossM3Dt, TransLossWBM3, TransCum, TransLossQ):
        _transmission_loss_accumulate(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ)
        return
    TransLossWBM3 += TransLossM3Dt
    TransCum += TransLossM3Dt
    TransLossQ += TransLossM3Dt / DtRouting
