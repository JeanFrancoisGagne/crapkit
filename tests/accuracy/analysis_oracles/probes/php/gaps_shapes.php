<?php
// Shapes stock lizard 1.24.0 reads another way. Hand counts from NIST
// SP 500-235 sec. 4.1: words 3 (and, or), coalesce 2 (??), matched 4 (three
// match arms, the default excluded; ccn_mod 2).
function words($a, $b, $c)
{
    return $a and $b or $c;
}

function coalesce($s)
{
    return $s ?? "none";
}

function matched($n)
{
    return match ($n) {
        1 => "one",
        2 => "two",
        3 => "three",
        default => "many",
    };
}
