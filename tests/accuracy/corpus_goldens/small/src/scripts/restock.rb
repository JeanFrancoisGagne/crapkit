# Ruby: blocks that close with end, a modifier after an expression, and a do block.
class Restock
  def self.plan(stock, limit)
    if stock
      if limit > 0
        puts limit
      end
    end
    while limit > 0
      limit -= 1
      if stock.empty?
        puts limit
      end
    end
  end

  def label(size)
    return "none" if size.nil?
    if size > 100
      "large"
    elsif size > 10
      "medium"
    else
      "small"
    end
  end

  def save_all(items)
    items.each do |item|
      item.save if item.valid? && item.changed?
    end
  end
end
