// A .ipp inline template implementation header.
template <typename T>
T sum_positive(const T *items, int count)
{
    T total = 0;
    for (int i = 0; i < count; ++i) {
        if (items[i] > 0) {
            total += items[i];
        }
    }
    return total;
}
