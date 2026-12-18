"""

Copyright 2019 European Union

Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission
subsequent versions of the EUPL (the "Licence");

You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:

https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt

Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed
on an "AS IS" basis, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

"""
from __future__ import absolute_import, print_function

import numpy as np

from ..global_modules.add1 import loadmap, loadmap_base, makenumpy, defsoil
from ..global_modules.settings import LisSettings, MaskInfo
from ..global_modules.errors import LisfloodError
from . import HydroModule
from numba import njit
from .numba_helpers import are_float64, are_float64_arrays


# Compiled expressions

def _lower_zone_outflow_expr(LowerZoneK, LZ, LZThreshold):
    LZOutflow = np.minimum(LowerZoneK * LZ, LZ - LZThreshold)
    LZOutflow = np.maximum(LZOutflow, 0.0)
    LZ -= LZOutflow
    return LZOutflow


_lower_zone_outflow_kernel = njit(parallel=True, fastmath=False, cache=True)(_lower_zone_outflow_expr)


def lower_zone_outflow(LowerZoneK, LZ, LZThreshold):
    """ Outflow out of the lower zone [mm per model time step], from the linear reservoir (LowerZoneK * LZ). It
    stops when the storage LZ is below its threshold LZThreshold. LZ is reduced by the outflow (in place).
    LowerZoneK and LZThreshold are maps or numbers. """
    if are_float64_arrays(LZ) and are_float64(LowerZoneK, LZThreshold):
        return _lower_zone_outflow_kernel(LowerZoneK, LZ, LZThreshold)
    return _lower_zone_outflow_expr(LowerZoneK, LZ, LZThreshold)


def _lower_zone_percolation_and_loss_expr(LZ, GwPercUZLZPixel, GwLossStep, GwLossCUM):
    LZ += GwPercUZLZPixel
    GwLossLZ = np.maximum(np.minimum(GwLossStep, LZ), 0.0)
    LZNew = LZ - GwLossLZ
    GwLossCUM += GwLossLZ
    return GwLossLZ, LZNew


_lower_zone_percolation_and_loss_kernel = njit(parallel=True, fastmath=False, cache=True)(_lower_zone_percolation_and_loss_expr)


def lower_zone_percolation_and_loss(LZ, GwPercUZLZPixel, GwLossStep, GwLossCUM):
    """ Adds the percolation from the upper to the lower zone GwPercUZLZPixel to the storage LZ (in place) and takes
    the groundwater loss out of it: the loss is at most GwLossStep (GwLoss * DtDay) and at most the storage, not below 0.
    The loss is added to the cumulative loss GwLossCUM (in place). Returns the loss and the new storage [mm]. """
    if are_float64_arrays(LZ, GwPercUZLZPixel, GwLossStep, GwLossCUM):
        return _lower_zone_percolation_and_loss_kernel(LZ, GwPercUZLZPixel, GwLossStep, GwLossCUM)
    return _lower_zone_percolation_and_loss_expr(LZ, GwPercUZLZPixel, GwLossStep, GwLossCUM)


class groundwater(HydroModule):
    """
    # ************************************************************
    # ***** GROUNDWATER   *****************************************
    # ************************************************************
    """
    input_files_keys = {'all': ['UpperZoneTimeConstant', 'LowerZoneTimeConstant', 'LZInitValue',
                                'LZThreshold', 'UZInitValue', 'UZForestInitValue', 'UZIrrigationInitValue']}
    module_name = 'GroundWater'

    def __init__(self, groundwater_variable):
        self.var = groundwater_variable

    # --------------------------------------------------------------------------
    # --------------------------------------------------------------------------

    def initial(self):
        """ initial part of the groundwater module
        """

        # ********************************************
        # ****  Groundwater
        # ********************************************
        UpperZoneTimeConstant = loadmap('UpperZoneTimeConstant')
        LowerZoneTimeConstant = loadmap('LowerZoneTimeConstant')
        
        maskinfo = MaskInfo.instance()
        if isinstance(UpperZoneTimeConstant, float):
          MAP = []
          MAP = maskinfo.in_zero() + UpperZoneTimeConstant
          UpperZoneTimeConstant = []
          UpperZoneTimeConstant = MAP

        if isinstance(LowerZoneTimeConstant, float):
          MAP = []
          MAP = maskinfo.in_zero() + LowerZoneTimeConstant
          LowerZoneTimeConstant = []
          LowerZoneTimeConstant = MAP
        
        self.var.UpperZoneK = np.minimum(self.var.DtDay * (1 / UpperZoneTimeConstant), 1)
        self.var.LowerZoneK = np.minimum(self.var.DtDay * (1 / LowerZoneTimeConstant), 1)
        # Reservoir constants for upper- and lower zone
        # Minimize statement in case time constants greater than DtDay (again
        # unlikely, but you never know..)
        settings = LisSettings.instance()
        option = settings.options
        maskinfo = MaskInfo.instance()
        if option['InitLisflood']:
            LZAvInflowGuess = self.var.GwPerc - self.var.GwLoss
        else:
            try:
                # use loadmap base as we don't want to cache lzavin it in the calibration
                LZAvInflowGuess = np.minimum(loadmap_base('LZAvInflowMap'), self.var.GwPerc - self.var.GwLoss)
            except Exception as e:
                msg = "{} Repeat InitLisflood: LZAvin map not existing or not compatible with mask map".format(str(e))
                raise LisfloodError(msg)
            # Estimated average inflow rate into lower zone [mm/day]
            # By definition value cannot exceed GwPercValue!
            # LZAvinflowEstimate can be based on climatic data or baseflow
            # analysis, or directly from model (pre)run using "repLZAvInflowMap"
            # option.
        LZAvInflowGuess = makenumpy(LZAvInflowGuess)

        LZSteady = LZAvInflowGuess * LowerZoneTimeConstant
        # Steady-state amount of water in lower store [mm]
        LZInitValue = loadmap('LZInitValue')

        self.var.LZ = np.where(LZInitValue == -9999, LZSteady, LZInitValue)
        # Initialise lower store with steady-state value
        # if LZInitValue is set to -9999
        
        if option['InitLisflood']:
            self.var.LZInflowCUM = loadmap('LZInflowCUMInit') 
            self.var.TimeSinceStartPrerunChunkInit = loadmap('TimeSinceStartPrerunChunkInit')        
            if isinstance(self.var.TimeSinceStartPrerunChunkInit, float):
               MAP = []
               MAP = maskinfo.in_zero() +   self.var.TimeSinceStartPrerunChunkInit
               self.var.TimeSinceStartPrerunChunkInit= []
               self.var.TimeSinceStartPrerunChunkInit = MAP       
            # Cumulative lower zone inflow [mm]
            # Needed for calculation of average LZ inflow (initialisation)
            # Added the option to read LZInflowCUM from settings file: this is needed when the prerun is completed in separate chunks (e.g. 1990-200 and 2000-2010).
        else:
           self.var.NumDaysSpinUp = 0.0 # this allows to write lzavin in the model run, recommended ONLY when the run is done in 1 chunk
           self.var.TimeSinceStartPrerunChunkInit = 0.0 # this allows to write lzavin in the model run, recommended ONLY when the run is done in 1 chunk
           if isinstance(self.var.TimeSinceStartPrerunChunkInit, float):
               MAP = []
               MAP = maskinfo.in_zero() +   self.var.TimeSinceStartPrerunChunkInit
               self.var.TimeSinceStartPrerunChunkInit= []
               self.var.TimeSinceStartPrerunChunkInit = MAP              
           self.var.LZInflowCUM = maskinfo.in_zero() # this allows to write lzavin in the model run, recommended ONLY when the run is done in 1 chunk        

        # Water in lower store [mm]
        self.var.LZThreshold = loadmap('LZThreshold')
        # lz threshold =if lz falls below this there is no outflow to the channel from lz

        if not option["cropsEPIC"]:       
           self.var.UZ = self.var.allocateVariableAllVegetation()
           self.var.UZ.values[self.var.vegetation.index('Rainfed_prescribed')][:] = loadmap('UZInitValue')
           self.var.UZ.values[self.var.vegetation.index('Forest_prescribed')][:] = loadmap('UZForestInitValue')
           self.var.UZ.values[self.var.vegetation.index('Irrigated_prescribed')][:] = loadmap('UZIrrigationInitValue')         
        else:
            self.var.UZ = self.var.initialiseVariableAllVegetation('UZInitValue')

        # Water in upper store [mm]

        # TotalGroundWaterInit=ifthenelse(defined(self.var.MaskMap),self.var.UZ+self.var.LZ,scalar(0.0))
        # total amount of initial groundwater (or, more correctly, water stored
        # in Upper and Lower Zone [mm]

        # Initialising cumulative output variables
        # These are all needed to compute the cumulative mass balance error

        self.var.GwLossCUM = maskinfo.in_zero()
        # Cumulative groundwater loss [mm]

        self.var.GwPercUZLZ = self.var.allocateVariableAllVegetation()
        self.var.GwLossLZ = maskinfo.in_zero()
        self.var.UZOutflow = self.var.allocateVariableAllVegetation()
        self.var.LZOutflow = maskinfo.in_zero()
        self.var.LZAvInflow = maskinfo.in_zero()
        self.var.GwPercUZLZPixel = maskinfo.in_zero()
        self.var.GwLossPixel = maskinfo.in_zero()
        
    def dynamic(self):
        # outflow from LZ to channel stops when LZ is below its threshold.
        # LZ can be below its threshold because of water abstractions
        # NB: the helper updates self.var.LZ in place (LZ -= outflow); it returns the outflow only
        self.var.LZOutflow = lower_zone_outflow(self.var.LowerZoneK, self.var.LZ, self.var.LZThreshold)
        # Outflow out of lower zone [mm per model timestep]
        # No outflow if LZ is below threshold
        self.var.LZOutflowToChannel = self.var.LZOutflow
        # And the remaining amount goes to the channel
        # (the lower zone storage LZ is reduced by the outflow)
        # Update upper-, lower zone storage

        self.var.UZOutflowPixel = self.var.deffraction(self.var.UZOutflow)
        # outflow from upper zone as pixel flow
        # to surface routing
        self.var.GwPercUZLZPixel = self.var.deffraction(self.var.GwPercUZLZ)
        #  Compute pixel-average flux
        # to Lower Zone

        # NB: the helper also updates self.var.GwLossCUM in place
        self.var.GwLossLZ, self.var.LZ = lower_zone_percolation_and_loss(self.var.LZ, self.var.GwPercUZLZPixel, self.var.GwLossStep, self.var.GwLossCUM)
        # (ground)water in lower response box [mm]: percolation from the upper zone added, then groundwater loss
        # same method as GWPerc
        # maximum value is controlled by GwLossStep (which is GWLoss*DtDay)
        # prevention to go negative, when LZ is negative

        self.var.GwLossPixel = self.var.GwLossLZ
        # from GROUNDWATER TRANSFER to here
        # Compute pixel-average fluxes
        # (GwLossCUM is increased by the loss in lower_zone_percolation_and_loss)
        self.var.GwLossWB = self.var.GwLossPixel
        # Accumulated groundwater loss over simulation period [mm]
        
        if  (self.var.TimeSinceStart > np.round(self.var.NumDaysSpinUp/self.var.DtDay)) : 
            self.var.LZInflowCUM += (self.var.GwPercUZLZPixel - self.var.GwLossLZ)
            # cumulative inflow into lower zone (can be used to improve
            self.var.LZInflowCUM = np.maximum(self.var.LZInflowCUM, 0.0)
            # LZInflowCUM would become negativ, if LZInit is set to high
            # therefore this line is preventing LZInflowCUM getting negativ
            self.var.LZAvInflow = (self.var.LZInflowCUM * self.var.InvDtDay) / ( self.var.TimeSinceStart + self.var.TimeSinceStartPrerunChunkInit[0] - np.round(self.var.NumDaysSpinUp/self.var.DtDay))
            # Average inflow into lower zone over executed time steps [mm/day]
            self.var.TimeSinceStartPrerunChunk = self.var.TimeSinceStartPrerunChunkInit + self.var.TimeSinceStart - np.round(self.var.NumDaysSpinUp/self.var.DtDay)
       

        self.var.LZOutflowToChannelPixel = self.var.LZOutflowToChannel
