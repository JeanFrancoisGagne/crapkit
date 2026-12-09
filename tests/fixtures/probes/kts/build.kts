// A Kotlin script: its functions read as in a .kt file. Hand: limit ccn 2,
// label ccn 3 (two when arms, else excluded; ccn_mod 2).
fun limit(n: Int): Int {
    if (n > 10) {
        return 10
    }
    return n
}

fun label(n: Int): String {
    when (n) {
        0 -> return "zero"
        1 -> return "one"
        else -> return "many"
    }
}

println(limit(3) + label(1).length)
