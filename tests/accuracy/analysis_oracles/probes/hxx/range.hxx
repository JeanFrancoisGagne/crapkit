// A C++ header with the .hxx suffix. Hand ccn, NIST SP 500-235 sec. 4.1:
// Range::contains 3 (&&, ||), Range::width 1.
#pragma once

struct Range {
    int lo;
    int hi;

    bool contains(int v) const {
        return v >= lo && v <= hi || lo == hi;
    }

    int width() const {
        return hi - lo;
    }
};
