"""Deployment settings shared by the independent run and generation queues."""
import os
import re


def dispatch_workers():
    value = os.environ.get('SIM_PLATFORM_DISPATCH_WORKERS', '2')
    if not re.fullmatch(r'[1-9][0-9]*', value):
        raise ValueError('SIM_PLATFORM_DISPATCH_WORKERS must be a positive integer')
    return int(value)
