// A Kotlin script: one function, and the top-level call that runs it.
fun channel(version: String): String {
    if (version.endsWith("-beta")) {
        return "beta"
    }
    return "stable"
}

println(channel("1.0.0"))
