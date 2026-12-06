// A C++ header with the .hh suffix. Hand ccn, NIST SP 500-235 sec. 4.1:
// clamp 3 (two ifs), sign 3 (a conditional operator inside another).
#pragma once

inline int clamp(int v, int lo, int hi) {
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

inline int sign(int v) {
    return v > 0 ? 1 : (v < 0 ? -1 : 0);
}
