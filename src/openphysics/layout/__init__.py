"""Native graph layout transport and daemon-owned execution.

Source projection, scheduling, process exclusion and durable generations have
separate owners. Merely reading graph or layout state never starts the solver.
"""
