-- Hand ccn, NIST SP 500-235 sec. 4.1: straight 1, four_deep 5, nested_loops 4,
-- flat_seven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
local function straight(a)
  local b = a + 1
  return b
end

local function four_deep(a, b, c, d)
  if a then
    if b then
      if c then
        if d then
          return 1
        end
      end
    end
  end
  return 0
end

local function nested_loops(n)
  local t = 0
  for i = 1, n do
    for j = 1, n do
      for k = 1, n do
        t = t + 1
      end
    end
  end
  return t
end

local function flat_seven(a)
  local n = 0
  if a == 1 then n = n + 1 end
  if a == 2 then n = n + 1 end
  if a == 3 then n = n + 1 end
  if a == 4 then n = n + 1 end
  if a == 5 then n = n + 1 end
  if a == 6 then n = n + 1 end
  if a == 7 then n = n + 1 end
  return n
end

return { straight, four_deep, nested_loops, flat_seven }
