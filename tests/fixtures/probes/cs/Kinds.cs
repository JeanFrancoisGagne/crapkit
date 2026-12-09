// One decision kind per method, hand-counted from NIST SP 500-235 sec. 4.1
// (ccn_std; ccn_mod counts a switch once):
// If 2, ElseIf 3, Loops 5, Cases 3 (mod 2), Logic 3, Ternary 2, Coalesce 2,
// Catches 3. The constructor holds no decision: 1. The auto-property Count has
// no body and is no function.
using System;

public class Kinds
{
    public Kinds()
    {
        Count = 0;
    }

    public int Count { get; set; }

    int If(int a)
    {
        if (a > 0)
        {
            return 1;
        }
        return 0;
    }

    int ElseIf(int a)
    {
        if (a > 0)
        {
            return 1;
        }
        else if (a < 0)
        {
            return -1;
        }
        else
        {
            return 0;
        }
    }

    int Loops(int[] xs, int n)
    {
        int t = 0;
        for (int i = 0; i < n; i++)
        {
            t++;
        }
        foreach (int x in xs)
        {
            t += x;
        }
        while (t > 100)
        {
            t--;
        }
        do
        {
            t++;
        } while (t < 0);
        return t;
    }

    int Cases(int a)
    {
        switch (a)
        {
            case 1:
                return 10;
            case 2:
                return 20;
            default:
                return 0;
        }
    }

    bool Logic(bool a, bool b, bool c)
    {
        return a && b || c;
    }

    int Ternary(int a)
    {
        return a > 0 ? 1 : 0;
    }

    string Coalesce(string s)
    {
        return s ?? "none";
    }

    int Catches(string s)
    {
        try
        {
            return int.Parse(s);
        }
        catch (FormatException)
        {
            return 1;
        }
        catch (OverflowException)
        {
            return 2;
        }
    }
}
