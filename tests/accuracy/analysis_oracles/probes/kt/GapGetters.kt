// Gap: property getters. Hand: each getter is a row named after its property,
// with its own span: first (line 6, ccn 2) and second (lines 9-14, ccn 2).
// Stock lizard 1.24.0 names both `get`, and the expression-bodied first runs
// past its own line.
class Gauge(private val x: Int) {
    val first: Int get() = if (x > 0) 1 else 0

    val second: Int
        get() {
            if (x < 0) {
                return -1
            }
            return 0
        }
}
