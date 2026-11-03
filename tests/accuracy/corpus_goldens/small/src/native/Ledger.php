<?php
// PHP: a method with a foreach and an if, a match, and a function with a switch.
namespace Corpus;

class Ledger
{
    public function balance($entries)
    {
        $total = 0;
        foreach ($entries as $entry) {
            if ($entry > 0 && $entry < 1000) {
                $total += $entry;
            }
        }
        return $total;
    }

    public static function band($amount)
    {
        return match (true) {
            $amount < 10 => "small",
            $amount < 100 => "medium",
            default => "large",
        };
    }
}

function label($code)
{
    switch ($code) {
        case 1:
            return "open";
        case 2:
            return "closed";
        default:
            return "unknown";
    }
}
