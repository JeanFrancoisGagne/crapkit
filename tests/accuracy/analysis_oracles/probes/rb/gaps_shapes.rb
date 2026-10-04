# Gap shapes kept out of kinds.rb because stock lizard 1.24.0 reads them
# another way. Hand counts from NIST SP 500-235 sec. 4.1: negated 3 (two
# unless), until_loop 2, matched 3 (two in arms, the else excluded; ccn_mod 2),
# trailing 5 (four modifiers: unless, while, until, rescue).
def negated(a)
  unless a > 0
    return 1
  end
  unless a < 9
    return 2
  else
    return 3
  end
end

def until_loop(a)
  until a > 9
    a += 1
  end
  a
end

def matched(value)
  case value
  in Integer then 1
  in String then 2
  else 0
  end
end

def trailing(a)
  return 0 unless a
  a += 1 while a < 3
  a -= 1 until a < 9
  Integer(a) rescue 0
end
