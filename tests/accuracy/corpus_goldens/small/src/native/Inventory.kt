// Kotlin: a method with a for and an if, a when with no subject, and a
// top-level function with a do-while and an elvis.
package corpus

class Inventory(private val counts: Map<String, Int>) {
    fun restock(limit: Int): List<String> {
        val low = mutableListOf<String>()
        for ((name, count) in counts) {
            if (count < limit && name.isNotEmpty()) {
                low.add(name)
            }
        }
        return low
    }

    fun tier(count: Int): String {
        when {
            count < 10 -> return "low"
            count < 100 -> return "mid"
            else -> return "high"
        }
    }
}

fun backoff(start: Int, cap: Int?): Int {
    var delay = start
    do {
        delay *= 2
    } while (delay < (cap ?: 1000))
    return delay
}
