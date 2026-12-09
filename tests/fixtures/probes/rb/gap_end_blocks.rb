# Gap: blocks close with end. Hand (Sonar v1.7): deep is the four-if shape,
# cognitive 10, nesting 4; mixed (two nested ifs, then a while holding an if)
# is ccn 5, cognitive 6, nesting 2.
def deep(a, b, c, d)
  if a
    if b
      if c
        if d
          return 1
        end
      end
    end
  end
  0
end

def mixed(a, b, n)
  if a
    if b
      return 1
    end
  end
  while n > 0
    if n == 5
      return 2
    end
    n -= 1
  end
  0
end
