# Gap shapes where stock lizard 1.24.0 ends a method early. Hand: chosen
# spans lines 4-13, ccn 3 (two if); upper spans 15-20, ccn 2. lizard ends
# chosen at the assigned if's end (line 9) and upper at `r.end` (line 16).
def chosen(a, b)
  x = if a
    1
  else
    2
  end
  if b
    x
  end
end

def upper(r, b)
  s = r.end
  if b
    s
  end
end
