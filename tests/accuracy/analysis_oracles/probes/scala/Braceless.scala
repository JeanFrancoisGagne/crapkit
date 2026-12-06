// Scala 3 blocks with no braces, hand-counted from NIST SP 500-235 sec. 4.1 and
// Sonar v1.7, which charges each catch clause: caughtThenMatched ccn 4, cognitive 4,
// depth 2; matchedThenCaught ccn 4, cognitive 5, depth 2; collected ccn 2 (a partial
// function), cognitive 1, where the tree-sitter counter reads no block after the `:`;
// declared ccn 2 (the if; the case class decides nothing), cognitive 2.
object Braceless {
  def caughtThenMatched(s: String): Int = {
    try s.toInt
    catch
      case e: NumberFormatException => s match
        case "" => 0
        case _ => 1
      case e: RuntimeException => 2
  }

  def matchedThenCaught(n: Int, s: String): Int = {
    n match
      case 1 =>
        try s.toInt
        catch
          case e: NumberFormatException => 0
          case e: RuntimeException => 1
      case 2 => 2
      case _ => 3
  }

  def collected(xs: List[Int]): List[String] = {
    xs.collect:
      case 1 => "one"
      case 2 => "two"
  }

  def declared(n: Int): Int = {
    case class P(x: Int)
    if (n > 0) P(n).x else 0
  }
}
