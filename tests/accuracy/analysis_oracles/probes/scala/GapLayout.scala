// Gap: Scala 3 layout. Hand from NIST SP 500-235 sec. 4.1 and Sonar v1.7:
// marked ccn 2, cognitive 1 (the match; its end marker decides nothing);
// endedIf ccn_std 2, ccn 2, cognitive 2 (the if and its else; its end marker
// decides nothing, where the tree-sitter counter reads cognitive 3); laterArm
// cognitive 4, nesting 2 (the match, the if at depth 1 and its else); size is a row,
// line 33; loopedIf ccn 3, cognitive 3, nesting 2 (the do-while, the if at depth 1).
object GapLayout {
  def marked(n: Int): Int = {
    n match
      case 1 => 0
      case _ => 1
    end match
  }

  def endedIf(n: Int): Int = {
    if n > 0 then
      1
    else
      0
    end if
  }

  def laterArm(n: Int, k: Int): Int = {
    n match
      case 1 => 0
      case 2 =>
        if (k > 0) 1 else 2
      case _ => 3
  }

  val items = List(1, 2)

  def size: Int = {
    if (items.isEmpty) 0 else items.length
  }

  def loopedIf(n: Int): Int = {
    var t = n
    do {
      if (t > 2) t -= 1
      t += 1
    } while (t < 0)
    t
  }

  // nestedThen ccn 3, cognitive 5, nesting 2: the if, the if at depth 1 and the
  // two elses; each body with no braces holds the lines indented inside it.
  def nestedThen(n: Int): Int = {
    if n > 0 then
      if n > 1 then
        1
      else
        2
    else
      0
  }

  // thenBelow ccn 3, cognitive 5, nesting 2: a `then` that starts its line goes
  // on with the if, so the if inside it sits at depth 1.
  def thenBelow(n: Int, k: Int): Int = {
    if n > 0
    then
      if k > 0 then 1 else 2
    else 0
  }

  // guardedArm ccn 4, cognitive 6, nesting 2: the match, the guard at depth 1,
  // the if in the guarded arm at depth 1 and its else; a guard holds no level.
  // The tree-sitter counter charges no guard here (ccn_std 3, cognitive 4).
  def guardedArm(n: Int, k: Int): Int = {
    n match
      case x if x > 0 =>
        if (k > 0) 1 else 2
      case _ => 0
  }
}
