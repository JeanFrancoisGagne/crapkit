<?php
// Hand ccn, NIST SP 500-235 sec. 4.1: straight 1, fourDeep 5, nestedLoops 4,
// flatSeven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
function straight($a)
{
    $b = $a + 1;
    return $b;
}

function fourDeep($a, $b, $c, $d)
{
    if ($a) {
        if ($b) {
            if ($c) {
                if ($d) {
                    return 1;
                }
            }
        }
    }
    return 0;
}

function nestedLoops($n)
{
    $t = 0;
    for ($i = 0; $i < $n; $i++) {
        for ($j = 0; $j < $n; $j++) {
            for ($k = 0; $k < $n; $k++) {
                $t++;
            }
        }
    }
    return $t;
}

function flatSeven($a)
{
    $n = 0;
    if ($a == 1) $n++;
    if ($a == 2) $n++;
    if ($a == 3) $n++;
    if ($a == 4) $n++;
    if ($a == 5) $n++;
    if ($a == 6) $n++;
    if ($a == 7) $n++;
    return $n;
}
