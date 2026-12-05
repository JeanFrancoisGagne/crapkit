// Gap: a def written on its object's opening line. Hand: first is a row, line
// 3, ccn 2. Stock lizard 1.24.0 lists first at lines 3-4, one line late.
object GapOpeningLine { def first(a: Int): Int = if (a > 0) 1 else 0
  def second(a: Int): Int = a + 1
}
