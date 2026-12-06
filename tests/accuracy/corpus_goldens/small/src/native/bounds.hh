// A .hh header with a saturating step helper.
#pragma once

inline int step_toward(int current, int target, int limit)
{
    int delta = target - current;
    if (delta > limit) {
        return current + limit;
    }
    if (delta < -limit) {
        return current - limit;
    }
    return target;
}
