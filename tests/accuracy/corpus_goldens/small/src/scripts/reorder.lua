-- Hand counts (ccn, cognitive, nesting): M.plan 4, 4, 2; M.label 4, 3, 1;
-- M.drain 3, 3, 2.
local M = {}

function M.plan(stock, limit)
  local orders = {}
  for name, count in pairs(stock) do
    if count < limit then
      orders[name] = limit - count
    elseif count > limit * 2 then
      orders[name] = 0
    end
  end
  return orders
end

function M.label(size)
  if size == nil or size < 0 then
    return "none"
  end
  if size > 100 then
    return "many"
  end
  return "some"
end

function M.drain(queue)
  local taken = 0
  repeat
    local item = table.remove(queue)
    if item then
      taken = taken + 1
    end
  until #queue == 0
  return taken
end

return M
