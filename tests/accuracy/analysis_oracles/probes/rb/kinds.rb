# One decision kind per method, hand-counted from NIST SP 500-235 sec. 4.1
# (ccn_std; ccn_mod counts a case once): if_only 2, else_if 3, loops 3,
# cases 3 (mod 2), logic 3, words 3, ternary 2, rescues 3, modifiers 3.
class Kinds
  def if_only(a)
    if a > 0
      return 1
    end
    0
  end

  def else_if(a)
    if a > 0
      1
    elsif a < 0
      -1
    else
      0
    end
  end

  def loops(xs)
    t = 0
    for x in xs
      t += x
    end
    while t > 100
      t -= 1
    end
    t
  end

  def cases(a)
    case a
    when 1 then 10
    when 2 then 20
    else 0
    end
  end

  def logic(a, b, c)
    a && b || c
  end

  def words(a, b, c)
    a and b or c
  end

  def ternary(a)
    a > 0 ? 1 : 0
  end

  def rescues(s)
    Integer(s)
  rescue ArgumentError
    1
  rescue TypeError
    2
  end

  def modifiers(a)
    return 1 if a > 9
    return 2 if a < 0
    0
  end

  def self.build
    new
  end
end
