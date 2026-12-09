-- Gap: blocks close with end. Hand (Sonar v1.7): deep is the four-if shape,
-- cognitive 10, nesting 4; mixed (two nested ifs, then a while holding an if)
-- is ccn 5, cognitive 6, nesting 2.
local function deep(a, b, c, d)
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

local function mixed(a, b, n)
  if a then
    if b then
      return 1
    end
  end
  while n > 0 do
    if n == 5 then
      return 2
    end
    n = n - 1
  end
  return 0
end

return { deep, mixed }
