"""Zero-tolerance difference counts and first unequal coordinates by trajectory field."""
import numpy as np


def compare(fields, key, index, measured, stored):
    measured, stored = np.asarray(measured), np.asarray(stored)
    if measured.shape != stored.shape:
        raise ValueError(f'{key}: native shape {measured.shape} differs from dataset shape {stored.shape}')
    row = fields.setdefault(key, {'frames': 0, 'different_frames': 0})
    row['frames'] += 1
    difference = np.not_equal(measured, stored)
    if difference.any():
        row['different_frames'] += 1
        if 'first_frame' not in row:
            coords = tuple(np.argwhere(difference)[0])
            row.update(first_frame=index, first_coordinate=list(map(int, coords)),
                       upstream_value=measured[coords].item(), platform_value=stored[coords].item())
