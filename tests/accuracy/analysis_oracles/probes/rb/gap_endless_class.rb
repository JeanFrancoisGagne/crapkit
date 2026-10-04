# Gap: an endless def inside a class, followed by another def. Hand: sign
# spans line 5 only, ccn 2; after spans lines 7-9, ccn 1. Stock lizard 1.24.0
# runs sign's span to the class's end.
class Gauge
  def sign(x) = x > 0 ? 1 : 0

  def after
    1
  end
end
