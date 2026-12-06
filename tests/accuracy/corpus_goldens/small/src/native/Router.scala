package corpus

object Router {
  def route(path: String): Int = {
    path match {
      case "/" => 0
      case "/users" => 1
      case _ => 2
    }
  }

  def codes(xs: List[Int]): List[String] = {
    xs.collect {
      case 200 => "ok"
      case 404 => "missing"
    }
  }

  def load(name: String): Int = {
    try {
      name.toInt
    } catch {
      case _: NumberFormatException => -1
      case _: IllegalArgumentException => -2
    }
  }
}
