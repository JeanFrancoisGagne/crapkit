// A .hxx template header.
#pragma once

template <typename T>
struct SpanRange {
    T low;
    T high;

    bool contains(T value) const
    {
        return value >= low && value <= high;
    }
};
