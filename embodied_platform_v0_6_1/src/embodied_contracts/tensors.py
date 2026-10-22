"""Wire Tensor codec: little endian, C contiguous, exact byte count; no pickle."""
import math
import numpy as np
from . import simulation_pb2 as p
DTYPES={p.TENSOR_DTYPE_BOOL:np.dtype('?'),p.TENSOR_DTYPE_UINT8:np.dtype('u1'),p.TENSOR_DTYPE_INT32:np.dtype('<i4'),p.TENSOR_DTYPE_INT64:np.dtype('<i8'),p.TENSOR_DTYPE_FLOAT32:np.dtype('<f4'),p.TENSOR_DTYPE_FLOAT64:np.dtype('<f8')}
def encode(name,array,dtype=None):
    array=np.asarray(array)
    if dtype is None:
        dtype=next((k for k,v in DTYPES.items() if v.kind==array.dtype.kind and v.itemsize==array.dtype.itemsize),None)
    if dtype not in DTYPES:raise ValueError('unsupported dtype')
    a=np.ascontiguousarray(array,dtype=DTYPES[dtype]);return p.Tensor(name=name,dtype=dtype,shape=a.shape,data=a.tobytes(order='C'))
def decode(tensor,shape=None,dtype=None,max_bytes=33554432):
    if tensor.dtype not in DTYPES:raise ValueError('unsupported dtype')
    if dtype is not None and tensor.dtype!=dtype:raise ValueError('dtype mismatch')
    dims=tuple(tensor.shape)
    if len(dims)>8 or any(x<=0 for x in dims):raise ValueError('invalid rank or shape')
    expected=math.prod(dims)*DTYPES[tensor.dtype].itemsize
    if expected>max_bytes or len(tensor.data)!=expected:raise ValueError('invalid tensor byte length')
    if shape is not None and dims!=tuple(shape):raise ValueError('shape mismatch')
    if tensor.dtype==p.TENSOR_DTYPE_BOOL and any(x not in (0,1) for x in tensor.data):raise ValueError('BOOL bytes must be 0/1')
    return np.frombuffer(tensor.data,dtype=DTYPES[tensor.dtype]).reshape(dims)
