# Gap: a modifier inside a one-line block outside any class. Hand: braced
# (lines 3-5) and blocked (7-9) are rows, ccn 2 each. Stock lizard 1.24.0 lists none.
def braced(xs)
  xs.each { |x| puts x if x }
end

def blocked(xs)
  xs.each do |x| puts x if x end
end
