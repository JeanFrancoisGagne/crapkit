<?php
// One decision kind per method, hand-counted from NIST SP 500-235 sec. 4.1
// (ccn_std; ccn_mod counts a switch once): ifOnly 2, elseIf 4 (elseif and
// else if), loops 5, cases 3 (mod 2), logic 3, ternary 2, catches 3.
class Kinds
{
    public function ifOnly($a)
    {
        if ($a > 0) {
            return 1;
        }
        return 0;
    }

    public function elseIf($a)
    {
        if ($a > 0) {
            return 1;
        } elseif ($a < 0) {
            return -1;
        } else if ($a == 0) {
            return 0;
        } else {
            return 2;
        }
    }

    public function loops($xs)
    {
        $t = 0;
        for ($i = 0; $i < 3; $i++) {
            $t++;
        }
        foreach ($xs as $x) {
            $t += $x;
        }
        while ($t > 100) {
            $t--;
        }
        do {
            $t++;
        } while ($t < 0);
        return $t;
    }

    public function cases($a)
    {
        switch ($a) {
            case 1:
                return 10;
            case 2:
                return 20;
            default:
                return 0;
        }
    }

    public function logic($a, $b, $c)
    {
        return $a && $b || $c;
    }

    public function ternary($a)
    {
        return $a > 0 ? 1 : 0;
    }

    public function catches($s)
    {
        try {
            return intdiv(10, $s);
        } catch (DivisionByZeroError $e) {
            return 1;
        } catch (TypeError $e) {
            return 2;
        }
    }

    public static function make()
    {
        return new Kinds();
    }
}
