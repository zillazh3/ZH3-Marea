"""Layout of the simulation state, shared by sim.py and behaviors.py."""

# glyph channels (rows of the state matrix S)
X, Y, VX, VY, R, VR, SC, VS, Q, VQ, SEP, VSEP, A, FLASH, CUTA, DELAY, KICK, FREE, REL = range(19)
NCH = 19
# word channels (rows of W): phase, phase timer, morph state / previous state / morph timer, event counter, rebuild duration
PH, PT, MI, MP, MT, EC, DUR = range(7)
NW = 7

# gravity phases
HOLD, DROP, RISE = 0, 1, 2
# fragment phases
WHOLE, DRIFT, REBUILD = 0, 1, 2

MAX_GHOSTS = 24
RMF = 0.45  # reduced-motion attenuation of amplitudes and impulses
