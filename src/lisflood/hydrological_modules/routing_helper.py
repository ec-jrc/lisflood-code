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
Expressions with powers are in the last section.
"""
from __future__ import absolute_import, print_function
import numpy as np
from numba import njit
from .numba_helpers import select_float, with_numpy_where, are_float64_arrays, are_bool_arrays


# ---------------------------------------------------------------------------
# Sideflow assembly
# ---------------------------------------------------------------------------

def _sideflow_kinematic_expr(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting):
    return select_float(IsChannelKinematic, SideflowChanM3 * InvChanLength * InvDtRouting, 0.0)


_sideflow_kinematic_kernel = njit(parallel=True, fastmath=False, cache=True)(_sideflow_kinematic_expr)
_sideflow_kinematic_numpy = with_numpy_where(_sideflow_kinematic_expr)


def sideflow_kinematic(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting):
    """ Sideflow [m3/s/m channel length] in kinematic and split routing cells from the sideflow volume [m3]
    per routing sub step; 0 in the other cells. """
    if are_float64_arrays(SideflowChanM3, InvChanLength) and are_bool_arrays(IsChannelKinematic):
        return _sideflow_kinematic_kernel(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting)
    return _sideflow_kinematic_numpy(SideflowChanM3, IsChannelKinematic, InvChanLength, InvDtRouting)


def _sideflow_mct_expr(SideflowChanM3, IsChannelMCT, InvDtRouting):
    return select_float(IsChannelMCT, SideflowChanM3 * InvDtRouting, 0.0)


_sideflow_mct_kernel = njit(parallel=True, fastmath=False, cache=True)(_sideflow_mct_expr)
_sideflow_mct_numpy = with_numpy_where(_sideflow_mct_expr)


def sideflow_mct(SideflowChanM3, IsChannelMCT, InvDtRouting):
    """ Sideflow [m3/s] in MCT cells from the sideflow volume [m3] per routing sub step; 0 in the other cells. """
    if are_float64_arrays(SideflowChanM3) and are_bool_arrays(IsChannelMCT):
        return _sideflow_mct_kernel(SideflowChanM3, IsChannelMCT, InvDtRouting)
    return _sideflow_mct_numpy(SideflowChanM3, IsChannelMCT, InvDtRouting)


# ---------------------------------------------------------------------------
# MCT: consistency of the average and the instantaneous outflow
# ---------------------------------------------------------------------------

def _mct_clamp_avg_expr(ChanQ, ChanQAvgDt, IsChannelMCT):
    # Case 1: average outflow too small relative to the instantaneous outflow (flood arrival)
    ChanQAvgDt1 = select_float(IsChannelMCT & (ChanQ > 0.1) & (ChanQAvgDt < 0.1 * ChanQ), ChanQ, ChanQAvgDt)
    # Case 2: average outflow too large relative to the instantaneous outflow (flood recession / cold start),
    # evaluated on the result of case 1
    return select_float(IsChannelMCT & (ChanQAvgDt1 > 0.1) & (ChanQ < 0.1 * ChanQAvgDt1), ChanQ, ChanQAvgDt1)


_mct_clamp_avg_kernel = njit(parallel=True, fastmath=False, cache=True)(_mct_clamp_avg_expr)
_mct_clamp_avg_numpy = with_numpy_where(_mct_clamp_avg_expr)


def mct_clamp_avg(ChanQ, ChanQAvgDt, IsChannelMCT):
    """ New average outflow in MCT cells where it differs by more than a factor 10 from the instantaneous
    outflow ChanQ: set to ChanQ (case 1: average too small, then case 2: average too large). """
    if are_float64_arrays(ChanQ, ChanQAvgDt) and are_bool_arrays(IsChannelMCT):
        return _mct_clamp_avg_kernel(ChanQ, ChanQAvgDt, IsChannelMCT)
    return _mct_clamp_avg_numpy(ChanQ, ChanQAvgDt, IsChannelMCT)


def _dismask_warning_flag_expr(ChanQ, ChanQAvgDt):
    return np.any(((ChanQ > 100.) | (ChanQAvgDt > 100.)) & ((ChanQ > 10 * ChanQAvgDt) | (ChanQ < 0.1 * ChanQAvgDt)))


_dismask_warning_flag_kernel = njit(parallel=True, fastmath=False, cache=True)(_dismask_warning_flag_expr)


def dismask_warning_flag(ChanQ, ChanQAvgDt):
    """ True if, in at least one cell where ChanQ or ChanQAvgDt exceeds 100 m3/s, ChanQ is more than 10 times
    larger or smaller than ChanQAvgDt. """
    if are_float64_arrays(ChanQ, ChanQAvgDt):
        return bool(_dismask_warning_flag_kernel(ChanQ, ChanQAvgDt))
    return bool(_dismask_warning_flag_expr(ChanQ, ChanQAvgDt))


# ---------------------------------------------------------------------------
# Split routing: main channel and second line of routing
# ---------------------------------------------------------------------------

def _split_sideflow_main_channel_expr(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
    SideflowRatio = select_float((ChanM3Kin + Chan2M3Kin) > 0, ChanM3Kin / (ChanM3Kin + Chan2M3Kin), 0.0)
    Sideflow1Chan = select_float((ChanM3Kin + Chan2M3Kin - Chan2M3Start) > M3Limit,
                                 SideflowRatio * SideflowChan, SideflowChan)
    return select_float(np.abs(SideflowChan) < 1e-7, SideflowChan, Sideflow1Chan)


_split_sideflow_main_channel_kernel = njit(parallel=True, fastmath=False, cache=True)(_split_sideflow_main_channel_expr)
_split_sideflow_main_channel_numpy = with_numpy_where(_split_sideflow_main_channel_expr)


def split_sideflow_main_channel(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
    """ Part of the sideflow [m3/s/m] given to the main channel: all of it when the total storage above
    bankfull is below M3Limit or when the sideflow is negligible, else the share of the main channel in the
    total storage. """
    if are_float64_arrays(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan):
        return _split_sideflow_main_channel_kernel(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan)
    return _split_sideflow_main_channel_numpy(ChanM3Kin, Chan2M3Kin, Chan2M3Start, M3Limit, SideflowChan)


def _split_sideflow_second_line_expr(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
    return (SideflowChan - Sideflow1Chan) + Chan2QStart * InvChanLength


_split_sideflow_second_line_kernel = njit(parallel=True, fastmath=False, cache=True)(_split_sideflow_second_line_expr)


def split_sideflow_second_line(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
    """ Sideflow [m3/s/m] of the second line of routing: the part not given to the main channel plus the
    constant discharge QLimit (Chan2QStart) per metre of channel length. """
    if are_float64_arrays(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength):
        return _split_sideflow_second_line_kernel(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength)
    return _split_sideflow_second_line_expr(SideflowChan, Sideflow1Chan, Chan2QStart, InvChanLength)


def _split_total_outflow_expr(ChanQKin, Chan2QKin, QLimit):
    return np.maximum(ChanQKin + Chan2QKin - QLimit, 0.0)


_split_total_outflow_kernel = njit(parallel=True, fastmath=False, cache=True)(_split_total_outflow_expr)


def split_total_outflow(ChanQKin, Chan2QKin, QLimit):
    """ Total outflow of the two lines of routing: main channel + second line - QLimit, not below 0. """
    if are_float64_arrays(ChanQKin, Chan2QKin, QLimit):
        return _split_total_outflow_kernel(ChanQKin, Chan2QKin, QLimit)
    return _split_total_outflow_expr(ChanQKin, Chan2QKin, QLimit)


def _split_total_storage_expr(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
    return ChanM3Kin + Chan2M3Kin - Chan2M3Start


_split_total_storage_kernel = njit(parallel=True, fastmath=False, cache=True)(_split_total_storage_expr)


def split_total_storage(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
    """ Total channel storage [m3]: main channel + second line - bankfull volume of the second line. """
    if are_float64_arrays(ChanM3Kin, Chan2M3Kin, Chan2M3Start):
        return _split_total_storage_kernel(ChanM3Kin, Chan2M3Kin, Chan2M3Start)
    return _split_total_storage_expr(ChanM3Kin, Chan2M3Kin, Chan2M3Start)


def _split_second_line_storage_expr(Chan2M3Kin, Chan2M3Start):
    return select_float((Chan2M3Kin - Chan2M3Start) < 0.0, Chan2M3Start, Chan2M3Kin)


_split_second_line_storage_kernel = njit(parallel=True, fastmath=False, cache=True)(_split_second_line_storage_expr)
_split_second_line_storage_numpy = with_numpy_where(_split_second_line_storage_expr)


def split_second_line_storage(Chan2M3Kin, Chan2M3Start):
    """ Storage [m3] of the second line of routing, not below its bankfull volume Chan2M3Start. """
    if are_float64_arrays(Chan2M3Kin, Chan2M3Start):
        return _split_second_line_storage_kernel(Chan2M3Kin, Chan2M3Start)
    return _split_second_line_storage_numpy(Chan2M3Kin, Chan2M3Start)


def _split_cross_section_area_above_bankfull_expr(Chan2M3Kin, Chan2M3Start, InvChanLength):
    return (Chan2M3Kin - Chan2M3Start) * InvChanLength


_split_cross_section_area_above_bankfull_kernel = njit(parallel=True, fastmath=False, cache=True)(
    _split_cross_section_area_above_bankfull_expr)


def split_cross_section_area_above_bankfull(Chan2M3Kin, Chan2M3Start, InvChanLength):
    """ Cross-section area [m2] above bankfull of the second line of routing. """
    if are_float64_arrays(Chan2M3Kin, Chan2M3Start, InvChanLength):
        return _split_cross_section_area_above_bankfull_kernel(Chan2M3Kin, Chan2M3Start, InvChanLength)
    return _split_cross_section_area_above_bankfull_expr(Chan2M3Kin, Chan2M3Start, InvChanLength)


# ---------------------------------------------------------------------------
# Transmission loss
# ---------------------------------------------------------------------------

def _transmission_loss_volume_expr(ChanQAvgDt, TransOut, TransSub, DtRouting):
    TransOut = select_float(TransSub > 1e-6, TransOut, ChanQAvgDt)
    return select_float((ChanQAvgDt - TransOut) > 0.0, (ChanQAvgDt - TransOut) * DtRouting, 0.0)


_transmission_loss_volume_kernel = njit(parallel=True, fastmath=False, cache=True)(_transmission_loss_volume_expr)
_transmission_loss_volume_numpy = with_numpy_where(_transmission_loss_volume_expr)


def transmission_loss_volume(ChanQAvgDt, TransOut, TransSub, DtRouting):
    """ Transmission loss volume [m3] of a routing sub step: (ChanQAvgDt - TransOut) * DtRouting where positive.
    TransOut is the outflow after transmission loss; it is replaced by ChanQAvgDt (no loss) where
    TransSub <= 1e-6. """
    if are_float64_arrays(ChanQAvgDt, TransOut, TransSub):
        return _transmission_loss_volume_kernel(ChanQAvgDt, TransOut, TransSub, DtRouting)
    return _transmission_loss_volume_numpy(ChanQAvgDt, TransOut, TransSub, DtRouting)


def _transmission_loss_accumulate_expr(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ):
    TransLossWBM3 += TransLossM3Dt
    TransCum += TransLossM3Dt
    TransLossQ += TransLossM3Dt / DtRouting


_transmission_loss_accumulate_kernel = njit(parallel=True, fastmath=False, cache=True)(
    _transmission_loss_accumulate_expr)


def transmission_loss_accumulate(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ):
    """ Adds the transmission loss volume of the sub step [m3] to the water balance and cumulated sums (in
    place) and its discharge equivalent [m3/s] to the reported loss discharge (in place). """
    if are_float64_arrays(TransLossM3Dt, TransLossWBM3, TransCum, TransLossQ):
        _transmission_loss_accumulate_kernel(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ)
        return
    _transmission_loss_accumulate_expr(TransLossM3Dt, DtRouting, TransLossWBM3, TransCum, TransLossQ)


# ---------------------------------------------------------------------------
# Expressions with powers
# Exponents may be maps (float64 arrays) or scalars. Set USE_COMPILED_POWERS = False to evaluate them with numpy.
# ---------------------------------------------------------------------------

USE_COMPILED_POWERS = True

# numpy evaluates array ** scalar with sqrt, square or reciprocal for these exponents, which can differ in the
# last bit from pow(); such scalar exponents are left to numpy.
_NUMPY_SPECIAL_SCALAR_EXPONENTS = (-1.0, 0.0, 0.5, 1.0, 2.0)


def _is_kernel_exponent(e):
    """ True for a float64 map, or a float scalar (or 0-d array) that numpy evaluates with the general pow(). """
    if isinstance(e, np.ndarray) and e.dtype == np.float64 and e.ndim > 0:
        return True
    if isinstance(e, (float, np.float64)) or (isinstance(e, np.ndarray) and e.dtype == np.float64):
        return float(e) not in _NUMPY_SPECIAL_SCALAR_EXPONENTS
    return False


def use_kernel(arrays, exponents=(), scalars=()):
    """ True if the compiled kernels apply: switch on, arrays float64, exponents as in _is_kernel_exponent,
    other scalar operands float64 arrays or float scalars. """
    if not USE_COMPILED_POWERS:
        return False
    if not all(isinstance(a, np.ndarray) and a.dtype == np.float64 for a in arrays):
        return False
    if not all(isinstance(s, (float, np.float64)) or (isinstance(s, np.ndarray) and s.dtype == np.float64)
               for s in scalars):
        return False
    return all(_is_kernel_exponent(e) for e in exponents)


def _channel_m3_from_q_expr(ChanLength, ChannelAlpha, Q, Beta):
    return ChanLength * ChannelAlpha * Q ** Beta


_channel_m3_from_q_kernel = njit(parallel=True, fastmath=False, cache=True)(_channel_m3_from_q_expr)


def channel_m3_from_q(ChanLength, ChannelAlpha, Q, Beta):
    """ Channel storage [m3] from discharge Q [m3/s]: ChanLength * ChannelAlpha * Q**Beta. """
    if use_kernel((ChanLength, ChannelAlpha, Q), (Beta,)):
        return _channel_m3_from_q_kernel(ChanLength, ChannelAlpha, Q, Beta)
    return _channel_m3_from_q_expr(ChanLength, ChannelAlpha, Q, Beta)


def _q_from_channel_m3_expr(M3, InvChanLength, InvChannelAlpha, InvBeta):
    return (M3 * InvChanLength * InvChannelAlpha) ** InvBeta


_q_from_channel_m3_kernel = njit(parallel=True, fastmath=False, cache=True)(_q_from_channel_m3_expr)


def q_from_channel_m3(M3, InvChanLength, InvChannelAlpha, InvBeta):
    """ Discharge [m3/s] from channel storage M3 [m3]: (M3 / (ChanLength * ChannelAlpha))**(1/Beta),
    with the inverse channel length and inverse alpha as operands. """
    if use_kernel((M3, InvChanLength, InvChannelAlpha), (InvBeta,)):
        return _q_from_channel_m3_kernel(M3, InvChanLength, InvChannelAlpha, InvBeta)
    return _q_from_channel_m3_expr(M3, InvChanLength, InvChannelAlpha, InvBeta)


def _trans_out_expr(Q, UpTrans, TransSub, TransPower1):
    return select_float(UpTrans, (Q ** (1.0 / TransPower1) - TransSub) ** TransPower1, Q)


_trans_out_kernel = njit(parallel=True, fastmath=False, cache=True)(_trans_out_expr)
_trans_out_numpy = with_numpy_where(_trans_out_expr)


def trans_out(Q, UpTrans, TransSub, TransPower1):
    """ Outflow [m3/s] of a reach with transmission loss (Rao and Maurer 1996) where UpTrans is True; Q elsewhere. """
    if (use_kernel((Q,), (TransPower1,), (TransSub,))
            and (isinstance(TransPower1, np.ndarray) and TransPower1.ndim > 0
                 or _is_kernel_exponent(1.0 / TransPower1))
            and isinstance(UpTrans, np.ndarray) and UpTrans.dtype == np.bool_):
        return _trans_out_kernel(Q, UpTrans, TransSub, TransPower1)
    return _trans_out_numpy(Q, UpTrans, TransSub, TransPower1)


def _flow_velocity_expr(Q, CrossSectionArea):
    return np.minimum(Q / CrossSectionArea, 0.36 * Q ** 0.24)


_flow_velocity_kernel = njit(parallel=True, fastmath=False, cache=True)(_flow_velocity_expr)


def flow_velocity(Q, CrossSectionArea):
    """ Flow velocity [m/s]: Q [m3/s] / cross section area [m2], limited by the Wollheim (2006) velocity 0.36 * Q**0.24. """
    if use_kernel((Q, CrossSectionArea)):
        return _flow_velocity_kernel(Q, CrossSectionArea)
    return _flow_velocity_expr(Q, CrossSectionArea)
