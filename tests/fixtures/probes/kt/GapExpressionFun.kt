// Gap (lizard #493): an expression-bodied fun. Hand: sign has ccn 3 (if,
// else if), pick 2, an extension function signOf ccn 3 (two when arms, the
// else excluded; ccn_mod 2). Stock lizard 1.24.0 lists none of them.
fun sign(x: Int) = if (x > 0) 1 else if (x < 0) -1 else 0

fun <T> pick(a: T, b: T, c: Boolean) = if (c) a else b

fun Int.signOf(): Int = when {
    this > 0 -> 1
    this < 0 -> -1
    else -> 0
}
