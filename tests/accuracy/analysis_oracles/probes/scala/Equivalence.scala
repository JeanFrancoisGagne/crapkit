// Hand ccn, NIST SP 500-235 sec. 4.1: straight 1, fourDeep 5, nestedLoops 4,
// flatSeven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
object Equivalence {
  def straight(a: Int): Int = {
    val b = a + 1
    b
  }

  def fourDeep(a: Boolean, b: Boolean, c: Boolean, d: Boolean): Int = {
    if (a) {
      if (b) {
        if (c) {
          if (d) {
            return 1
          }
        }
      }
    }
    0
  }

  def nestedLoops(n: Int): Int = {
    var t = 0
    for (i <- 0 until n) {
      for (j <- 0 until n) {
        for (k <- 0 until n) {
          t += 1
        }
      }
    }
    t
  }

  def flatSeven(a: Int): Int = {
    var n = 0
    if (a == 1) n += 1
    if (a == 2) n += 1
    if (a == 3) n += 1
    if (a == 4) n += 1
    if (a == 5) n += 1
    if (a == 6) n += 1
    if (a == 7) n += 1
    n
  }
}
