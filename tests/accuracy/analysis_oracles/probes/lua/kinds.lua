-- One decision kind per function, hand-counted from NIST SP 500-235 sec. 4.1:
-- if_only 2, else_if 3, loops 5, logic 3. M.make and the anonymous function
-- assigned to M.twice hold no decision: 1.
local M = {}

local function if_only(a)
  if a > 0 then
    return 1
  end
  return 0
end

local function else_if(a)
  if a > 0 then
    return 1
  elseif a < 0 then
    return -1
  else
    return 0
  end
end

local function loops(xs)
  local t = 0
  for i = 1, #xs do
    t = t + xs[i]
  end
  for _, x in ipairs(xs) do
    t = t + x
  end
  while t > 100 do
    t = t - 1
  end
  repeat
    t = t + 1
  until t > 0
  return t
end

local function logic(a, b, c)
  return a and b or c
end

function M.make()
  return { if_only, else_if, loops, logic }
end

M.twice = function(x)
  return x * 2
end

return M
