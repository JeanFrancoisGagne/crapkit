-- Gap: colon methods. Hand: two rows named foo (line 5) and bar (line 10),
-- each ccn 2. Stock lizard 1.24.0 names both after their table, T.
local T = {}

function T:foo(a)
  if a then return 1 end
  return 0
end

function T:bar(b)
  if b then return 2 end
  return 0
end

return T
