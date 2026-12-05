# Hand ccn, NIST SP 500-235 sec. 4.1: straight 1, four_deep 5, nested_loops 4,
# flat_seven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
def straight(a)
  b = a + 1
  b
end

def four_deep(a, b, c, d)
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

def nested_loops(n)
  t = 0
  for i in 0...n
    for j in 0...n
      for k in 0...n
        t += 1
      end
    end
  end
  t
end

def flat_seven(a)
  n = 0
  if a == 1 then n += 1 end
  if a == 2 then n += 1 end
  if a == 3 then n += 1 end
  if a == 4 then n += 1 end
  if a == 5 then n += 1 end
  if a == 6 then n += 1 end
  if a == 7 then n += 1 end
  n
end
