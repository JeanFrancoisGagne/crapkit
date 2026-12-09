// One decision kind per function, hand-counted from NIST SP 500-235 sec. 4.1
// (ccn_std; ccn_mod counts a when once): ifOnly 2, elseIf 3, loops 4,
// cases 3 (mod 2), logic 3, elvis 2, catches 3.
class Kinds {
    fun ifOnly(a: Int): Int {
        if (a > 0) {
            return 1
        }
        return 0
    }

    fun elseIf(a: Int): Int {
        if (a > 0) {
            return 1
        } else if (a < 0) {
            return -1
        } else {
            return 0
        }
    }

    fun loops(xs: List<Int>): Int {
        var t = 0
        for (x in xs) {
            t += x
        }
        while (t > 100) {
            t--
        }
        do {
            t++
        } while (t < 0)
        return t
    }

    fun cases(a: Int): Int {
        when (a) {
            1 -> return 10
            2 -> return 20
            else -> return 0
        }
    }

    fun logic(a: Boolean, b: Boolean, c: Boolean): Boolean {
        return a && b || c
    }

    fun elvis(s: String?): String {
        return s ?: "none"
    }

    fun catches(s: String): Int {
        try {
            return s.toInt()
        } catch (e: NumberFormatException) {
            return 1
        } catch (e: IllegalStateException) {
            return 2
        }
    }
}
