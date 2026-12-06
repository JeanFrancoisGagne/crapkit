# Gap: a modifier inside a one-line block, braces or do ... end, in a class.
# Hand: braced spans lines 5-7 and blocked 15-17, ccn 2 each. Stock lizard
# 1.24.0 runs each one's span to its class's end.
class Shelf
  def braced(xs)
    xs.each { |x| puts x if x }
  end

  def after_braced
    1
  end
end

class Crate
  def blocked(xs)
    xs.each do |x| puts x if x end
  end

  def after_blocked
    1
  end
end
