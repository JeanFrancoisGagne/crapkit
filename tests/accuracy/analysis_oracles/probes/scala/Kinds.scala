// One decision kind per function, hand-counted from NIST SP 500-235 sec. 4.1:
// ifOnly 2, elseIf 3, loops 3, logic 3.
object Kinds {
  def ifOnly(a: Int): Int = {
    if (a > 0) {
      return 1
    }
    0
  }

  def elseIf(a: Int): Int = {
    if (a > 0) {
      1
    } else if (a < 0) {
      -1
    } else {
      0
    }
  }

  def loops(xs: List[Int]): Int = {
    var t = 0
    for (x <- xs) {
      t += x
    }
    while (t > 100) {
      t -= 1
    }
    t
  }

  def logic(a: Boolean, b: Boolean, c: Boolean): Boolean = {
    a && b || c
  }
}
