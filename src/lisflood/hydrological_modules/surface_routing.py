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

from ..global_modules.add1 import loadmap, makenumpy, compressArray
from ..global_modules.settings import MaskInfo, LisSettings
from .kinematic_wave_parallel import kinematicWave
from . import HydroModule
from numba import njit, prange
from .numba_helpers import select_float, with_numpy_where, are_float64, are_float64_arrays, are_bool_arrays
from .routing_helper import use_kernel


# Compiled expressions

# The kernels add the rows of a (rows, pixel) array one after the other (first to last row), the order in which
# numpy adds a few rows; they are used for up to this number of rows
_MAX_SEQUENTIAL_ROWS = 7


def _surface_runoff_fraction_expr(SoilFraction, AvailableWaterForInfiltration, Infiltration):
    return SoilFraction * np.maximum(AvailableWaterForInfiltration - Infiltration, 0.0)


def _runoff_and_sideflow_expr(DirectRunoff, RunoffSoil, RunoffOther, RunoffForest, UZOutflowPixel,
                              LZOutflowToChannelPixel, MMtoM3, InvPixelLength, InvDtSec):
    SurfaceRunoff = DirectRunoff + RunoffSoil
    TotalRunoff = SurfaceRunoff + UZOutflowPixel + LZOutflowToChannelPixel
    SideflowDirect = DirectRunoff * MMtoM3 * InvPixelLength * InvDtSec
    SideflowOther = RunoffOther * MMtoM3 * InvPixelLength * InvDtSec
    SideflowForest = RunoffForest * MMtoM3 * InvPixelLength * InvDtSec
    return SurfaceRunoff, TotalRunoff, SideflowDirect, SideflowOther, SideflowForest


_surface_runoff_fraction_cell = njit(fastmath=False, cache=True)(_surface_runoff_fraction_expr)
_runoff_and_sideflow_cell = njit(fastmath=False, cache=True)(_runoff_and_sideflow_expr)


@njit(parallel=True, fastmath=False, cache=True)
def _surface_runoff_soil_kernel(SoilFraction, AvailableWaterForInfiltration, Infiltration, iveg_pres, iveg):
    num_pixs = SoilFraction.shape[1]
    SurfaceRunSoil = np.empty(num_pixs)
    for pix in prange(num_pixs):
        Runoff = 0.0
        for k in range(iveg.size):
            Term = _surface_runoff_fraction_cell(SoilFraction[iveg_pres[k], pix],
                                                 AvailableWaterForInfiltration[iveg[k], pix], Infiltration[iveg[k], pix])
            Runoff = Term if k == 0 else Runoff + Term
        SurfaceRunSoil[pix] = Runoff
    return SurfaceRunSoil


def surface_runoff_soil(SoilFraction, AvailableWaterForInfiltration, Infiltration, iveg_list_pres, iveg_list):
    """ Surface runoff [mm] of the pixel from the vegetation fractions of one land use: for each fraction, the water
    available for infiltration that did not infiltrate, times the soil fraction, summed over the fractions.
    iveg_list_pres and iveg_list are the rows of the fractions in SoilFraction (prescribed vegetation) and in the
    (vegetation, pixel) arrays of the water available for infiltration and the infiltration. """
    if (are_float64_arrays(SoilFraction, AvailableWaterForInfiltration, Infiltration)
            and SoilFraction.ndim == 2 and AvailableWaterForInfiltration.ndim == 2 and Infiltration.ndim == 2
            and 0 < len(iveg_list) <= _MAX_SEQUENTIAL_ROWS and len(iveg_list) == len(iveg_list_pres)):
        return _surface_runoff_soil_kernel(SoilFraction, AvailableWaterForInfiltration, Infiltration,
                                           np.asarray(iveg_list_pres, dtype=np.int64),
                                           np.asarray(iveg_list, dtype=np.int64))
    return np.sum(_surface_runoff_fraction_expr(SoilFraction[iveg_list_pres], AvailableWaterForInfiltration[iveg_list],
                                                Infiltration[iveg_list]), 0)


@njit(parallel=True, fastmath=False, cache=True)
def _runoff_and_sideflow_kernel(DirectRunoff, SurfaceRunSoil, UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3,
                                InvPixelLength, InvDtSec, ilanduse_other, ilanduse_forest):
    num_landuse, num_pixs = SurfaceRunSoil.shape
    SurfaceRunoff = np.empty(num_pixs)
    TotalRunoff = np.empty(num_pixs)
    SideflowDirect = np.empty(num_pixs)
    SideflowOther = np.empty(num_pixs)
    SideflowForest = np.empty(num_pixs)
    for pix in prange(num_pixs):
        RunoffSoil = SurfaceRunSoil[0, pix]
        for k in range(1, num_landuse):
            RunoffSoil = RunoffSoil + SurfaceRunSoil[k, pix]
        RunoffOther = SurfaceRunSoil[ilanduse_other[0], pix]
        for k in range(1, ilanduse_other.size):
            RunoffOther = RunoffOther + SurfaceRunSoil[ilanduse_other[k], pix]
        (SurfaceRunoff[pix], TotalRunoff[pix], SideflowDirect[pix], SideflowOther[pix],
         SideflowForest[pix]) = _runoff_and_sideflow_cell(
            DirectRunoff[pix], RunoffSoil, RunoffOther, SurfaceRunSoil[ilanduse_forest, pix], UZOutflowPixel[pix],
            LZOutflowToChannelPixel[pix], MMtoM3[pix], InvPixelLength[pix], InvDtSec)
    return SurfaceRunoff, TotalRunoff, SideflowDirect, SideflowOther, SideflowForest


def runoff_and_sideflow(DirectRunoff, SurfaceRunSoil, UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3,
                        InvPixelLength, InvDtSec, ilanduse_other, ilanduse_forest):
    """ Surface runoff and total runoff [mm] of the pixel for this time step, and the sideflow [m3/s/m pixel-length]
    to the overland flow routing of the direct runoff area, the other (rainfed and irrigated) fractions and the
    forest. SurfaceRunSoil (land use, pixel) is the surface runoff of the soil fractions of each land use;
    ilanduse_other are the rows of the land uses routed as 'other' and ilanduse_forest the row of the forest.
    Returns SurfaceRunoff, TotalRunoff, SideflowDirect, SideflowOther, SideflowForest. """
    if (are_float64_arrays(DirectRunoff, SurfaceRunSoil, UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3)
            and are_float64(InvPixelLength, InvDtSec) and SurfaceRunSoil.ndim == 2
            and 0 < SurfaceRunSoil.shape[0] <= _MAX_SEQUENTIAL_ROWS
            and 0 < len(ilanduse_other) <= _MAX_SEQUENTIAL_ROWS):
        # InvPixelLength is a number or a pixel map (user defined grid size)
        return _runoff_and_sideflow_kernel(DirectRunoff, SurfaceRunSoil, UZOutflowPixel, LZOutflowToChannelPixel,
                                           MMtoM3, np.broadcast_to(InvPixelLength, DirectRunoff.shape), InvDtSec,
                                           np.asarray(ilanduse_other, dtype=np.int64), int(ilanduse_forest))
    return _runoff_and_sideflow_expr(DirectRunoff, np.sum(SurfaceRunSoil, 0), np.sum(SurfaceRunSoil[ilanduse_other], 0),
                                     SurfaceRunSoil[ilanduse_forest], UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3,
                                     InvPixelLength, InvDtSec)


def _overland_flow_storage_and_runoff_expr(PixelLength, OFAlphaDirect, OFAlphaOther, OFAlphaForest,
                                           OFQDirect, OFQOther, OFQForest, Beta, OFQDirectAvg, OFQOtherAvg, OFQForestAvg,
                                           IsChannel, DtSec, M3toMM, UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3,
                                           InvNoRoutSteps):
    OFM3Direct = PixelLength * OFAlphaDirect * OFQDirect ** Beta
    OFM3Other = PixelLength * OFAlphaOther * OFQOther ** Beta
    OFM3Forest = PixelLength * OFAlphaForest * OFQForest ** Beta
    Qall = OFQDirect + OFQOther + OFQForest
    QallAvg = OFQDirectAvg + OFQOtherAvg + OFQForestAvg
    M3all = OFM3Direct + OFM3Other + OFM3Forest
    OFToChanM3 = select_float(IsChannel, QallAvg * DtSec, 0.0)
    WaterDepth = M3all * M3toMM
    ToChanM3Runoff = (UZOutflowPixel + LZOutflowToChannelPixel) * MMtoM3 + OFToChanM3
    ToChanM3RunoffDt = ToChanM3Runoff * InvNoRoutSteps
    return (OFM3Direct, OFM3Other, OFM3Forest, Qall, QallAvg, M3all, OFToChanM3, WaterDepth, ToChanM3Runoff,
            ToChanM3RunoffDt)


_overland_flow_storage_and_runoff_kernel = njit(parallel=True, fastmath=False, cache=True)(_overland_flow_storage_and_runoff_expr)
_overland_flow_storage_and_runoff_numpy = with_numpy_where(_overland_flow_storage_and_runoff_expr)


def overland_flow_storage_and_runoff(PixelLength, OFAlphaDirect, OFAlphaOther, OFAlphaForest,
                                     OFQDirect, OFQOther, OFQForest, Beta, OFQDirectAvg, OFQOtherAvg, OFQForestAvg,
                                     IsChannel, DtSec, M3toMM, UZOutflowPixel, LZOutflowToChannelPixel, MMtoM3,
                                     InvNoRoutSteps):
    """ Overland flow after the routing of the direct runoff area, the other fractions and the forest.
    The storage [m3] of each component is PixelLength * OFAlpha * OFQ**Beta (OFQ: discharge [m3/s]); Qall, QallAvg
    and M3all are the sums over the 3 components of the discharge, the average discharge and the storage. The average
    overland flow in channel pixels (IsChannel) is added to the channel (OFToChanM3, [m3]); WaterDepth is the storage
    in [mm]; ToChanM3Runoff is the groundwater outflow plus OFToChanM3 [m3] and ToChanM3RunoffDt the part of it for
    one routing sub step. Returns OFM3Direct, OFM3Other, OFM3Forest, Qall, QallAvg, M3all, OFToChanM3, WaterDepth,
    ToChanM3Runoff, ToChanM3RunoffDt. """
    if (use_kernel((OFAlphaDirect, OFAlphaOther, OFAlphaForest, OFQDirect, OFQOther, OFQForest), (Beta,))
            and are_float64_arrays(OFQDirectAvg, OFQOtherAvg, OFQForestAvg, M3toMM, UZOutflowPixel,
                                   LZOutflowToChannelPixel, MMtoM3)
            and are_float64(PixelLength, DtSec, InvNoRoutSteps) and are_bool_arrays(IsChannel)):
        return _overland_flow_storage_and_runoff_kernel(PixelLength, OFAlphaDirect, OFAlphaOther, OFAlphaForest,
                                                        OFQDirect, OFQOther, OFQForest, Beta, OFQDirectAvg, OFQOtherAvg,
                                                        OFQForestAvg, IsChannel, DtSec, M3toMM, UZOutflowPixel,
                                                        LZOutflowToChannelPixel, MMtoM3, InvNoRoutSteps)
    return _overland_flow_storage_and_runoff_numpy(PixelLength, OFAlphaDirect, OFAlphaOther, OFAlphaForest,
                                                   OFQDirect, OFQOther, OFQForest, Beta, OFQDirectAvg, OFQOtherAvg,
                                                   OFQForestAvg, IsChannel, DtSec, M3toMM, UZOutflowPixel,
                                                   LZOutflowToChannelPixel, MMtoM3, InvNoRoutSteps)


class surface_routing(HydroModule):

    """
    # ************************************************************
    # ***** SURFACE ROUTING **************************************
    # ************************************************************
    """
    input_files_keys = {'all': ['OFOtherInitValue', 'OFForestInitValue', 'OFDirectInitValue',
                                'Grad', 'GradMin', 'OFDepRef']}
    module_name = 'SurfaceRouting'

    def __init__(self, surface_routing_variable):
        self.var = surface_routing_variable

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the surface_routing module
        """
        maskinfo = MaskInfo.instance()
        # CM mod
        OFM3OtherInit = loadmap('OFOtherInitValue')
        OFM3ForestInit = loadmap('OFForestInitValue')
        OFM3DirectInit = loadmap('OFDirectInitValue')
        self.var.WaterDepth = maskinfo.in_zero()

        # self.var.WaterDepthInit =loadmap('WaterDepthInitValue')
        # self.var.WaterDepthInit = makenumpy(self.var.WaterDepthInit)
        # self.var.WaterDepth = self.var.WaterDepthInit.copy()
        # initial overland flow water depth [mm]
        # for initial water in CHANNEL see CHANNEL GEOMETRY section below!
        ## end CM mod

        self.var.OFM3Other = makenumpy(OFM3OtherInit)
        self.var.OFM3Forest = makenumpy(OFM3ForestInit)
        self.var.OFM3Direct = makenumpy(OFM3DirectInit)

# ************************************************************
# ***** ROUTING OF SURFACE RUNOFF
# ************************************************************

        Grad = np.maximum(loadmap('Grad'), loadmap('GradMin'))
        # Set gradient to minimum value to prevent MV creation later on.

        self.var.NoSubStepsOF = 1
        # Number of sub-steps applied in kinematic wave routing of the Overland Flow.
        # Number of sub-steps applied in kinematic wave routing. Currently fixed
        # at 1 (number of timeslices in kinwavestate, flux must have ordinal datatype!)

        OFWettedPerimeter = self.var.PixelLength + 2 * self.var.MMtoM * loadmap('OFDepRef')
        # Wetted perimeter overland flow [m] pixel width +
        # 2 times fixed reference depth
        # (Note that using grid size as flow width is a bit odd, as results will depend on cell size!)

        self.var.OFAlpha = (((self.var.NManning / np.sqrt(Grad)) ** self.var.Beta) * (OFWettedPerimeter ** self.var.AlpPow)).astype(float)
        self.var.InvOFAlpha  = 1 / self.var.OFAlpha
        # Alpha to separate int 3 different overland routing: forest, water and sealed area, remaining area
        # overland flow Alpha for kinematic wave
        # OFCrossSectionArea = self.var.MMtoM * self.var.WaterDepth * self.var.PixelLength
        # Overland flow initial cross-sectional area [m2]
        # OFM3all = OFCrossSectionArea * self.var.PixelLength
        # Initial overland flow storage [m3]
        # self.var.OFM3=[cover(OFM3all*self.var.OtherFraction,scalar(0.0)),cover(OFM3all*self.var.ForestFraction,scalar(0.0)),cover(OFM3all*(self.var.DirectRunoffFraction+self.var.WaterFraction),scalar(0.0))]

        # Initial overland discharge [m3 s-1]
        self.var.OFQDirect = ((self.var.OFM3Direct * self.var.InvPixelLength * self.var.InvOFAlpha.values[self.var.dim_runoff[1].index('Direct')])**(self.var.InvBeta)).astype(float)
        self.var.OFQOther = ((self.var.OFM3Other * self.var.InvPixelLength * self.var.InvOFAlpha.values[self.var.dim_runoff[1].index('Other')])**(self.var.InvBeta)).astype(float)
        self.var.OFQForest = ((self.var.OFM3Forest * self.var.InvPixelLength * self.var.InvOFAlpha.values[self.var.dim_runoff[1].index('Forest')])**(self.var.InvBeta)).astype(float)

        # cmcheck
        # do I need to initialise from self.var.OFQDirect?
        # Initial average overland discharge [m3 s-1]
        self.var.OFQDirectAvg = maskinfo.in_zero()
        self.var.OFQOtherAvg = maskinfo.in_zero()
        self.var.OFQForestAvg = maskinfo.in_zero()

    def initialSecond(self):
        """ 2nd initialisation part of the surface routing module:
            to be called after all needed parameters are set (PixelLength, LddToChan, Alpha...)
            PRE-PROCESSING OF FLOW DIRECTION MATRIX FOR PARALLELISED KINEMATIC WAVE ROUTING
        """
        dt_surf_routing = self.var.DtSec / self.var.NoSubStepsOF
        maskinfo = MaskInfo.instance()
        land_mask = ~maskinfo.info.mask
        settings = LisSettings.instance()
        flags = settings.flags

        self.direct_surface_router = kinematicWave(compressArray(self.var.LddToChan), land_mask, self.var.OFAlpha.values[self.var.dim_runoff[1].index('Direct')], self.var.Beta,\
                                                   self.var.PixelLength, dt_surf_routing, flagnancheck=flags['nancheck'])
        self.other_surface_router = kinematicWave(compressArray(self.var.LddToChan), land_mask, self.var.OFAlpha.values[self.var.dim_runoff[1].index('Other')], self.var.Beta,\
                                                  self.var.PixelLength, dt_surf_routing, flagnancheck=flags['nancheck'])
        self.forest_surface_router = kinematicWave(compressArray(self.var.LddToChan), land_mask, self.var.OFAlpha.values[self.var.dim_runoff[1].index('Forest')], self.var.Beta,\
                                                   self.var.PixelLength, dt_surf_routing, flagnancheck=flags['nancheck'])        
        
    def dynamic(self):
        """ dynamic part of the surface routing module
        """
        # ************************************************************
        # ***** COMPONENTS OF RUNOFF                               ***
        # ************************************************************

        self.var.SurfaceRunSoil = self.var.allocateDataArray([self.var.dim_landuse, self.var.dim_pixel])
        for landuse, veg_list in self.var.LANDUSE_VEGETATION.items():
            iveg_list,iveg_list_pres,ilanduse = self.var.get_indexes_from_landuse_and_veg_list_GLOBAL(landuse, veg_list)
            self.var.SurfaceRunSoil.values[ilanduse] = surface_runoff_soil(self.var.SoilFraction.values, self.var.AvailableWaterForInfiltration.values,
                                                                           self.var.Infiltration.values, iveg_list_pres, iveg_list)

        ilusevalues = []
        for luse in ["Rainfed","Irrigated"]:
            ilusevalues.append(self.var.epic_settings.soil_uses.index(luse))
        (self.var.SurfaceRunoff, self.var.TotalRunoff, SideflowDirect, SideflowOther, SideflowForest) = runoff_and_sideflow(
            self.var.DirectRunoff, self.var.SurfaceRunSoil.values, self.var.UZOutflowPixel, self.var.LZOutflowToChannelPixel,
            self.var.MMtoM3, self.var.InvPixelLength, self.var.InvDtSec, ilusevalues, self.var.epic_settings.soil_uses.index('Forest'))
        # SurfaceRunSoil is summed over its first axis (land use)
        # Surface runoff for this time step (mm)
        # Note that SurfaceRunoff ONLY includes surface runoff generated during current time
        # step (WaterDepth includes routed runoff from previous steps as well)

        # ************************************************************
        # ***** ROUTING SURFACE RUNOFF TO CHANNEL ********************
        # ************************************************************

        # Domain: whole pixel
        # Routing of overland flow to channel using kinematic wave
        # Note that all 'new' water is added as side-flow
        # All surface runoff that is generated during current time step added as side flow [m3/s/m pixel-length]

        self.direct_surface_router.kinematicWaveRouting(self.var.OFQDirectAvg,self.var.OFQDirect, SideflowDirect)
        self.other_surface_router.kinematicWaveRouting(self.var.OFQOtherAvg, self.var.OFQOther, SideflowOther)
        self.forest_surface_router.kinematicWaveRouting(self.var.OFQForestAvg, self.var.OFQForest, SideflowForest)
        
# to PCRASTER

        #SideflowDirect =  decompress(self.var.DirectRunoff * self.var.MMtoM3 * self.var.InvPixelLength * self.var.InvDtSec)
        #SideflowOther =  decompress((self.var.SurfaceRunOther + self.var.SurfaceRunIrrigation) * self.var.MMtoM3 * self.var.InvPixelLength * self.var.InvDtSec)
        #SideflowForest =  decompress(self.var.SurfaceRunForest * self.var.MMtoM3 * self.var.InvPixelLength * self.var.InvDtSec)
        # All surface runoff that is generated during current time
        # step added as side flow [m3/s/m pixel-length]

        # OFM3,OFQ=kinwavestate,kinwaveflux(LddToChan,OFM3,SideflowOF,OFAlpha,beta,NoSubStepsOF,DtSec,PixelLength)
        # self.var.OFQ=kinwaveflux(self.var.LddToChan,self.var.OFM3,SideflowOF,self.var.OFAlpha,self.var.Beta,self.var.NoSubStepsOF,self.var.DtSec,self.var.PixelLength)
        # self.var.OFM3=kinwavestate(self.var.LddToChan,self.var.OFM3,SideflowOF,self.var.OFAlpha,self.var.Beta,self.var.NoSubStepsOF,self.var.DtSec,self.var.PixelLength)

        #pcrOFM3Direct = decompress(self.var.OFM3Direct)
        #pcrOFM3Other = decompress(self.var.OFM3Other)
        #pcrOFM3Forest = decompress(self.var.OFM3Forest)

    #From here in PCRASTER format!

        #self.var.OFM3Direct = compressArray(kinwavestate(self.var.LddToChan, pcrOFM3Direct, SideflowDirect,
        #                      self.var.OFAlphaDirect, self.var.Beta, self.var.NoSubStepsOF, self.var.DtSec, self.var.PixelLengthPcr))
        #self.var.OFM3Other = compressArray(kinwavestate(self.var.LddToChan, pcrOFM3Other, SideflowOther,
        #                      self.var.OFAlphaOther, self.var.Beta, self.var.NoSubStepsOF, self.var.DtSec, self.var.PixelLengthPcr))
        #self.var.OFM3Forest = compressArray(kinwavestate(self.var.LddToChan, pcrOFM3Forest, SideflowForest,
        #                      self.var.OFAlphaForest, self.var.Beta, self.var.NoSubStepsOF, self.var.DtSec, self.var.PixelLengthPcr))
        # Route overland flow to channel using kinematic wave
        # OFQ in [m3/s]
    # End PCRASTER

        #self.var.OFQDirect = (self.var.OFM3Direct * self.var.InvPixelLength *
        #                    self.var.InvOFAlphaDirect)**(self.var.InvBeta)
        #self.var.OFQOther =(self.var.OFM3Other * self.var.InvPixelLength *
        #                    self.var.InvOFAlphaOther)**(self.var.InvBeta)
        #self.var.OFQForest=(self.var.OFM3Forest * self.var.InvPixelLength *
        #                    self.var.InvOFAlphaForest)**(self.var.InvBeta)

        
        # Overland flow storage for different components at the end of routing step [m3], total overland flow
        # discharge and storage [m3/s, m3], overland flow in channel pixels (in [m3]) added to channel
        # (calculated using the average flow), water depth [mm]
        (self.var.OFM3Direct, self.var.OFM3Other, self.var.OFM3Forest, self.var.Qall, self.var.QallAvg, self.var.M3all,
         self.var.OFToChanM3, self.var.WaterDepth, self.var.ToChanM3Runoff, self.var.ToChanM3RunoffDt) = overland_flow_storage_and_runoff(
            self.var.PixelLength,
            self.var.OFAlpha.values[self.var.dim_runoff[1].index('Direct')], self.var.OFAlpha.values[self.var.dim_runoff[1].index('Other')],
            self.var.OFAlpha.values[self.var.dim_runoff[1].index('Forest')],
            self.var.OFQDirect, self.var.OFQOther, self.var.OFQForest, self.var.Beta,
            self.var.OFQDirectAvg, self.var.OFQOtherAvg, self.var.OFQForestAvg,
            self.var.IsChannel, self.var.DtSec, self.var.M3toMM, self.var.UZOutflowPixel, self.var.LZOutflowToChannelPixel,
            self.var.MMtoM3, self.var.InvNoRoutSteps)
        ## self.var.ToChanM3Runoff = accuflux(self.var.LddToChan, (decompress(self.var.UZOutflowPixel) + decompress(self.var.LZOutflowToChannelPixel)) * self.var.MMtoM3) + self.var.OFToChanM3

        # All runoff that enters the channel: groundwater + surface runoff
        # Note that all groundwater/inter-flow is routed to nearest river pixel
        # within one time step
        # ToChanM3Runoff: [m3]; ToChanM3RunoffDt: runoff of 1 substep
