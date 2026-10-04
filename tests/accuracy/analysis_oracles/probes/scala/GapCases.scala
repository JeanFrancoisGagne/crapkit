// Gap: case arms. Hand from NIST SP 500-235 sec. 4.1: matched ccn_std 3 (two
// arms, `case _` the default; ccn_mod 2); partial ccn_std 3 (a two-case
// partial function, ccn_mod 2); caught ccn 4 (a three-case catch reads as
// Java's three catch clauses). crapkit's modified count read 1, 1 and 2 on
// 2026-09-25; this file records stock lizard 1.24.0's reading.
object GapCases {
  def matched(n: Int): String = {
    n match {
      case 1 => "one"
      case 2 => "two"
      case _ => "many"
    }
  }

  def partial(xs: List[Int]): List[String] = {
    xs.collect {
      case 1 => "one"
      case 2 => "two"
    }
  }

  def caught(s: String): Int = {
    try {
      s.toInt
    } catch {
      case e: NumberFormatException => 1
      case e: IllegalStateException => 2
      case e: RuntimeException => 3
    }
  }

  def looped(n: Int): Int = {
    var t = n
    do {
      t += 1
    } while (t < 0)
    t
  }
}
