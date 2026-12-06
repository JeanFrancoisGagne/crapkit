<?php
// Hand ccn, NIST SP 500-235 sec. 4.1: m 3 (the closure's if and the arrow's &&
// are m's), s 3, picked 3 (ccn_mod 2), matched 5 (four arms; ccn_mod 2), joined 3
// (&& and `and`). Cognitive (Sonar v1.7): s 2, picked 1, matched 1, joined 1.
class A
{
    public function m($xs, $k)
    {
        $f = function ($x) use ($k) {
            if ($x > $k) {
                return 1;
            }
            return 0;
        };
        $g = fn($x) => $x > 0 && $x < 9;
        return array_map($f, $xs);
    }

    public static function s($a, $b)
    {
        if ($a && $b) {
            return 1;
        }
        return 0;
    }
}

function picked($n)
{
    switch ($n) {
        case 1:
            return "one";
        case 2:
            return "two";
        default:
            return "many";
    }
}

function matched($n)
{
    return match ($n) {
        1 => "one",
        2 => "two",
        3 => "three",
        4 => "four",
        default => "many",
    };
}

function joined($a, $b, $c)
{
    return $a && $b and $c;
}

$top = fn($x) => $x > 0 ? 1 : 0;
