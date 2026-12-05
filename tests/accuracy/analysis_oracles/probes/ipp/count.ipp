// A C++ inline implementation file with the .ipp suffix. Hand ccn, NIST
// SP 500-235 sec. 4.1: count_positive 3 (for, if), pick 3 (two case labels,
// the default excluded; ccn_mod 2).
inline int count_positive(const int* xs, int n) {
    int t = 0;
    for (int i = 0; i < n; i++) {
        if (xs[i] > 0) {
            t++;
        }
    }
    return t;
}

inline int pick(int k) {
    switch (k) {
    case 1:
        return 10;
    case 2:
        return 20;
    default:
        return 0;
    }
}
