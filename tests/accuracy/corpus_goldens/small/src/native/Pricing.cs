// A .NET-shaped service class: a block namespace, a guard chain, a switch
// statement, an indexed for and a local function. None of csharp's limit shapes.
using System.Collections.Generic;

namespace Shop.Billing
{
    public class Pricing
    {
        public decimal Discount(decimal total, bool member, int coupons)
        {
            if (total <= 0)
            {
                return 0;
            }
            if (member && coupons > 0)
            {
                return total * 0.15m;
            }
            return member ? total * 0.05m : 0;
        }

        public string Tier(int points)
        {
            switch (points / 1000)
            {
                case 0:
                    return "bronze";
                case 1:
                    return "silver";
                default:
                    return "gold";
            }
        }

        public int Count(List<int> items)
        {
            int Weight(int item)
            {
                return item > 10 ? 2 : 1;
            }

            int sum = 0;
            for (int i = 0; i < items.Count; i++)
            {
                sum += Weight(items[i]);
            }
            return sum;
        }
    }
}
