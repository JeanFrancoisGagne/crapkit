// Hand ccn, NIST SP 500-235 sec. 4.1: Straight 1, FourDeep 5, NestedLoops 4,
// FlatSeven 8. Cognitive (Sonar v1.7): 0, 10, 6, 7; nesting: 0, 4, 3, 1.
public class Equivalence
{
    static int Straight(int a)
    {
        int b = a + 1;
        return b;
    }

    static int FourDeep(bool a, bool b, bool c, bool d)
    {
        if (a)
        {
            if (b)
            {
                if (c)
                {
                    if (d)
                    {
                        return 1;
                    }
                }
            }
        }
        return 0;
    }

    static int NestedLoops(int n)
    {
        int t = 0;
        for (int i = 0; i < n; i++)
        {
            for (int j = 0; j < n; j++)
            {
                for (int k = 0; k < n; k++)
                {
                    t++;
                }
            }
        }
        return t;
    }

    static int FlatSeven(int a)
    {
        int n = 0;
        if (a == 1) n++;
        if (a == 2) n++;
        if (a == 3) n++;
        if (a == 4) n++;
        if (a == 5) n++;
        if (a == 6) n++;
        if (a == 7) n++;
        return n;
    }
}
