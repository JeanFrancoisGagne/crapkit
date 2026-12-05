// Gap: a def whose body has no braces and starts on the line after its `=`.
// Hand from NIST SP 500-235 sec. 4.1 and Sonar v1.7: bracelessBody ccn 2,
// cognitive 1 (the match). The tree-sitter counter ends such a def on the line
// of the token after its body, so oracle.tsv holds no row for this file.
object GapBracelessBody {
  def bracelessBody(n: Int): Int =
    n match
      case 1 => 0
      case 2 => 1
      case _ => 2
}
