"""Simulator modules are imported only by isolated worker subprocesses."""

# Runner modules the run worker selects by benchmark id; its identity seeds each one.
NATIVE_RUNNERS = ("robocasa", "robotwin", "maniskill", "simpler")
