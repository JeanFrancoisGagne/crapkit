// Hand ccn, NIST SP 500-235 sec. 4.1: straight 1, fourDeep 5, nestedLoops 4,
// flatSeven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
object Equivalence {
    fun straight(a: Int): Int {
        val b = a + 1
        return b
    }

    fun fourDeep(a: Boolean, b: Boolean, c: Boolean, d: Boolean): Int {
        if (a) {
            if (b) {
                if (c) {
                    if (d) {
                        return 1
                    }
                }
            }
        }
        return 0
    }

    fun nestedLoops(n: Int): Int {
        var t = 0
        for (i in 0 until n) {
            for (j in 0 until n) {
                for (k in 0 until n) {
                    t++
                }
            }
        }
        return t
    }

    fun flatSeven(a: Int): Int {
        var n = 0
        if (a == 1) n++
        if (a == 2) n++
        if (a == 3) n++
        if (a == 4) n++
        if (a == 5) n++
        if (a == 6) n++
        if (a == 7) n++
        return n
    }
}
