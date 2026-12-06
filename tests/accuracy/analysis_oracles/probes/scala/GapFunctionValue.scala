// Gap: a function value assigned with val. Hand: sign is a row, line 4, ccn 3
// (if, else if). Stock lizard 1.24.0 lists no function.
object GapFunctionValue {
  val sign = (x: Int) => if (x > 0) 1 else if (x < 0) -1 else 0
}
