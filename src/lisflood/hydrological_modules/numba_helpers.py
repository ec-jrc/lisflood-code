"""
Copyright 2019 European Union
Licensed under the EUPL, Version 1.2 or as soon they will be approved by the European Commission  subsequent versions of the EUPL (the "Licence");
You may not use this work except in compliance with the Licence.
You may obtain a copy of the Licence at:
https://joinup.ec.europa.eu/sites/default/files/inline-files/EUPL%20v1_2%20EN(1).txt
Unless required by applicable law or agreed to in writing, software distributed under the Licence is distributed on an "AS IS" basis,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the Licence for the specific language governing permissions and limitations under the Licence.

Pieces shared by the compiled expressions of the hydrological modules:
- select_float: element-wise select, usable inside numba-compiled array expressions;
- operand checks: a compiled kernel is used only when every array operand is a float64 numpy array and every scalar
  operand is a float64 number (masks: bool arrays). Otherwise the same expression is evaluated by numpy, so that
  numpy's type promotion of mixed float32/float64 operands (modelPrecision=float32, float32 static maps) is kept;
- with_numpy_where: the numpy form of an expression written with select_float.
"""
from __future__ import absolute_import, print_function
import types
import numpy as np
from numba import vectorize


@vectorize(['float64(boolean, float64, float64)', 'float32(boolean, float32, float32)'], cache=True)
def select_float(condition, x, y):
    """ Element-wise select: x where condition is True, else y (float64 or float32 arrays).
    Defined as a numba ufunc so the compiler can merge it with the surrounding array
    expressions into a single parallel loop.
    """
    return x if condition else y


def with_numpy_where(expression):
    """ The expression function with np.where in place of select_float. Called from Python, select_float picks
    the float64 loop for float32 operands, whereas np.where keeps the type promotion of numpy; the expression
    is therefore evaluated with np.where outside the compiled kernel. """
    namespace = dict(expression.__globals__)
    namespace['select_float'] = np.where
    return types.FunctionType(expression.__code__, namespace, expression.__name__, expression.__defaults__,
                              expression.__closure__)


def is_float64(x):
    """ True for a float64 numpy array or a float64 scalar (Python float or numpy float64). """
    if isinstance(x, np.ndarray):
        return x.dtype == np.float64
    return isinstance(x, (float, np.float64))


def are_float64(*operands):
    """ True if all operands are float64 arrays or float64 scalars. """
    return all(is_float64(x) for x in operands)


def are_float64_arrays(*arrays):
    """ True if all operands are float64 numpy arrays. """
    return all(isinstance(a, np.ndarray) and a.dtype == np.float64 for a in arrays)


def are_bool_arrays(*arrays):
    """ True if all operands are boolean numpy arrays. """
    return all(isinstance(a, np.ndarray) and a.dtype == np.bool_ for a in arrays)
